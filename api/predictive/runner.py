"""The original collect -> prepare -> fit -> score -> publish daily job.

No import-time database access, schema creation, generation lookup or fallback.
"""
from datetime import datetime,timezone
import json,math,re,subprocess,sys,time
from pathlib import Path
from pgvector.psycopg2 import register_vector
from api.db.connection import connect_db
from . import source
from .contracts import ContractError,fingerprint
from .encoder import TextEncoder
from .artifacts import current_config,model_config,save_model,load_model
from .prepare import prepare
from .metadata_refresh import refresh_catalog
from .train import train
from .scoring import score
from .publication import writer_lock,source_signature,install_staging,stage_vectors,stage_training,stage_predictions,publish,verify
from .recovery import load_associations
from .progress import Reporter,clean_metrics
from .provenance import source_sha256,versions
from .pending import PendingVectors

ROOT=Path(__file__).resolve().parents[2]


def _published_scoring_inputs(conn, incumbent, snapshot):
    """Attach saved availability and the exact published feature space without inference."""
    from .features import compatible
    from .history_scope import partition_history
    from .prepare import cache

    snapshot = partition_history(snapshot)
    snapshot['as_of'] = incumbent['completed_at']
    inputs = {key: incumbent[key] for key in ('contract','contract_hash','feature_space_id')}
    inputs['snapshot'] = snapshot
    vectors = {}
    for kind in ('media_text','watch','user'):
        vectors[kind] = {}
        for key, saved in cache(conn,kind,commit=False).items():
            row = dict(saved['provenance'],embedding=saved['embedding'])
            compatible(row,inputs,kind)
            vectors[kind][key] = row
    for kind, records, field in (('media_text',snapshot['media'],'rating_key'),
                                  ('watch',snapshot['events'],'watch_id')):
        saved = vectors[kind]
        if saved.keys() != {str(row[field]) for row in records}:
            raise ContractError('Score-only source coverage differs from the published '+kind+' vectors')
        for row in records:
            previous = saved[str(row[field])]['source']
            if any(key not in previous or previous[key] != value for key,value in row.items()):
                raise ContractError('Score-only source values differ from the published '+kind+' vectors')
            if kind=='watch':
                row.update(available_at=previous.get('available_at'),
                           verified_started_at=previous.get('verified_started_at'))
    return inputs,vectors['media_text'],vectors['watch'],vectors['user']


def run_score_only(conn, directory, *, output=lambda event:print(json.dumps(event),flush=True)):
    """Publish scores and SHAP while preserving the entire fitted release."""
    import resource
    from api.services.app_settings import resolve_settings
    from .contracts import utc
    from .diagnostics import ranking_comparison
    from .scoring import settings as scoring_settings

    started = time.monotonic()
    directory = Path(directory).resolve()
    reporter = Reporter(output)
    code_sha = source_sha256()
    register_vector(conn)
    with writer_lock(conn):
        with reporter.span('source_sync'):
            conn.set_session(readonly=True,isolation_level='REPEATABLE READ')
            try:
                incumbent = current_config(conn)
                if not incumbent:
                    raise ContractError('Score-only publication requires an active incumbent')
                bundle,vocabulary = load_model(incumbent)
                policy = scoring_settings(conn=conn)
                reporter.log_titles = resolve_settings(keys=['embeddings.log_titles'],
                    require_database=True,conn=conn)['embeddings.log_titles'].value
                with conn.cursor() as cur:
                    cur.execute('SELECT transaction_timestamp(),(SELECT count(*) FROM public.recommendations)')
                    scored_at,previous_count = cur.fetchone()
                scored_at = utc(scored_at).isoformat()
                reporter.bind(fingerprint([incumbent['model_sha256'],scored_at]))
                snapshot = source.read_snapshot(conn)
                source_hash = source_signature(conn,snapshot=snapshot)
                inputs,media,watches,users = _published_scoring_inputs(conn,incumbent,snapshot)
            finally:
                conn.rollback()
                conn.set_session(readonly=False,isolation_level='READ COMMITTED')
        reporter.done('source_sync',quarantined=inputs['snapshot']['watch_coverage']['quarantined_watch_events'])
        for stage in ('media_text','watch','users','training_data','train_model','semantic_labels'):
            reporter.skip(stage)
        with reporter.span('score_model',users=len(users)):
            install_staging(conn,recommendations_only=True)
            count = stage_predictions(conn,score(inputs,media,watches,users,bundle,vocabulary,policy=policy,
                progress=lambda **metrics:reporter.progress('score_model',**metrics),
                log=lambda operation,**fields:reporter.log('score_model',operation,**fields)),incumbent,scored_at)
            ranks = ranking_comparison(conn)
            with conn.cursor() as cur:
                cur.execute('''SELECT count(*),count(*) FILTER (WHERE n.predicted_probability IS DISTINCT FROM o.predicted_probability)
                    FROM prepared_recommendations n JOIN public.recommendations o USING(username,rating_key)''')
                common,changed = cur.fetchone()
            conn.commit()
        reporter.done('score_model',predictions=count)
        if source_sha256()!=code_sha:
            raise ContractError('Predictor source changed during execution; no publication')
        with reporter.span('publication'):
            counts = publish(conn,incumbent,incumbent,source_hash,backup_directory=directory,scoring_policy=policy)
        reporter.done('publication',predictions=count)
        try:
            with reporter.span('verification'):
                if verify(conn,incumbent)!=counts:
                    raise ContractError('Post-commit population mismatch')
                conn.commit()
        except Exception:
            raise ContractError('Publication committed but final verification is incomplete; run read-only verify before retrying') from None
        reporter.done('verification',verified_vectors=sum(counts[k] for k in ('media_embeddings','watch_embeddings','user_embeddings')))
        reporter.done('shap',timing_known=False,contexts=counts['shap_prediction_context'],contributions=counts['shap_impact'])
        return dict(verified=True,score_only=True,model_sha256=incumbent['model_sha256'],scored_at=scored_at,
            model_completed_at=incumbent['completed_at'],watched_engagement_threshold=policy['scoring.watched_engagement_threshold'],
            previous_recommendations=previous_count,common_recommendations=common,changed_common_probabilities=changed,
            counts=counts,ranking_comparison=ranks,stage_seconds=reporter.elapsed,
            predictive_seconds=time.monotonic()-started,peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def run(conn,directory,*,frozen_source=None,plex=None,encoder=None,allow_stored_history=False,
        incumbent_evaluation=None,collect=True,policy=None,output=lambda event:print(json.dumps(event),flush=True),label=True):
    started=time.monotonic();directory=Path(directory).resolve()
    directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    reporter=Reporter(output)
    register_vector(conn)
    with writer_lock(conn):
        # Exact incumbent pinned under the execution lock, before any work.
        code_sha=source_sha256();software=versions()
        incumbent=current_config(conn);conn.commit()
        policy=source.settings() if not frozen_source else policy
        reporter.log_titles = policy.get('embeddings.log_titles',True)
        incumbent_ap=None
        if incumbent:
            if not re.fullmatch('[a-f0-9]{64}',str(incumbent.get('model_sha256',''))):
                raise ContractError('Exact incumbent model checksum is required before work')
            if incumbent.get('architecture')=='public-text-predictor/1.0':
                load_model(incumbent)
                incumbent_ap=incumbent['evaluation']['chronological']['average_precision']
            else:
                if (not incumbent_evaluation or incumbent_evaluation.get('model_sha256')!=incumbent.get('model_sha256')):
                    raise ContractError('Initial cutover needs an explicit incumbent evaluation bound to its model checksum')
                incumbent_ap=incumbent_evaluation.get('average_precision')
            if not isinstance(incumbent_ap,(float,int)) or not math.isfinite(incumbent_ap) or not 0<=incumbent_ap<=1:
                raise ContractError('Invalid incumbent AP baseline')
        # Check the prepared schema before ingestion; the job never applies migrations.
        with conn.cursor() as cur:
            for table in ('media_embeddings','watch_embeddings','user_embeddings'):
                cur.execute('SELECT provenance FROM public.'+table+' LIMIT 0')
            cur.execute('SELECT diagnostics,sample_weight FROM public.training_data LIMIT 0')
        conn.commit()
        pending=PendingVectors(conn);pending.require_schema()
        metadata_refresh=None
        refresh_metrics={}
        with reporter.span('source_sync'):
            if frozen_source:
                if collect:raise ContractError('Frozen replay cannot collect live inputs')
                snapshot=frozen_source
            else:
                if collect:
                    from api.db.connection import job_environment
                    process=subprocess.run([sys.executable,str(ROOT/'fetch_tautulli_data.py'),'--mode','incremental','--no-embeddings'],
                        cwd=ROOT,timeout=1800,env=job_environment())  # Retain collection diagnostics in the existing worker logs.
                    if process.returncode:raise ContractError('Source collection failed; previous predictions preserved')
                config=policy
                plex=plex or source.plex(config,directory/'plex-cache')
                metadata_refresh,expected_catalog,preview=refresh_catalog(conn,plex,apply=True,log=reporter.log)
                refresh_metrics=preview['metrics']
                # One short repeatable-read source snapshot, not a training-long transaction.
                conn.set_session(isolation_level='REPEATABLE READ',readonly=True)
                snapshot=source.read_snapshot(conn);snapshot['as_of']=datetime.now(timezone.utc).isoformat()
                if {str(row['rating_key']):row for row in snapshot['media']}!=expected_catalog:
                    raise ContractError('Catalog changed between metadata refresh and predictive snapshot')
                source_hash=source_signature(conn,snapshot=snapshot)
                conn.rollback();conn.set_session(isolation_level='READ COMMITTED',readonly=False)
                associations=None
                source.event_availability(config,snapshot)
                encoder=encoder or TextEncoder(config['ollama.host'],threads=config['ollama.threads'],timeout=config['ollama.timeout_s'])
            if frozen_source:
                # A replay must describe this isolated database's exact raw sources.
                raw=source.read_snapshot(conn)
                for field in ('media','events','feedback'):
                    supplied=[{k:r.get(k) for k in expected} for r,expected in zip(snapshot[field],raw[field])]
                    if len(snapshot[field])!=len(raw[field]) or supplied!=raw[field]:
                        raise ContractError('Frozen replay differs from isolated source rows')
                source_hash=source_signature(conn,snapshot=raw)
                associations=load_associations(conn,[str(r['rating_key']) for r in snapshot['media']]);conn.commit()
            from .history_scope import partition_history
            snapshot=partition_history(snapshot)
        reporter.done('source_sync',quarantined=snapshot['watch_coverage']['quarantined_watch_events'],**refresh_metrics)
        # New inference commits independently; the prepared public bundle stays private.
        inputs,media,watches,users,rows,summary=prepare(conn,snapshot,plex,encoder,associations,
            allow_stored_history=allow_stored_history,policy=policy,progress=reporter.progress,log=reporter.log,pending=pending,
            metadata_refresh=metadata_refresh)
        conn.commit()
        reporter.done('training_data',rows=summary['rows'],
            label_policy_skips=summary['skips'].get('label_policy',0),
            limited_history_skips=summary['skips'].get('limited_history',0))
        with reporter.span('train_model'):
            bundle,vocabulary,evaluation=train(inputs,media,watches,rows,summary,incumbent_ap=incumbent_ap,
                progress=lambda **metrics:reporter.progress('train_model',**metrics),
                warning=lambda value:reporter.log('train_model','quality_warning',**value),
                evaluated=lambda value:reporter.log('train_model','evaluation',evaluation=value))
        reporter.done('train_model',chronological_balanced_accuracy=evaluation['chronological']['balanced_accuracy'],
            chronological_average_precision=evaluation['chronological']['average_precision'],
            show_balanced_accuracy=evaluation['show_heldout']['balanced_accuracy'],quality_passed=all(evaluation['gates'].values()),
            quality_warning_count=len(evaluation['statistical_warnings']))
        bundle.update(source_sha256=code_sha,software_versions=software)
        model_path,model_hash=save_model(directory,bundle)
        config=model_config(inputs,bundle,model_path,model_hash,evaluation)
        config.update(source_sha256=code_sha,software_versions=software,
                      fit_settings=dict(seed=42,threshold=.5,n_estimators=100,max_depth=6,learning_rate=.1,subsample=.8,n_jobs=2),
                      workload_id=fingerprint([model_hash,source_hash]),source_hash=source_hash,
                      completed_at=snapshot['as_of'],dataset_summary=summary)
        reporter.bind(config['workload_id'])
        with reporter.span('score_model'):
            install_staging(conn);stage_vectors(conn,media,watches,users);stage_training(conn,rows)
            count=stage_predictions(conn,score(inputs,media,watches,users,bundle,vocabulary,policy=policy,
                progress=lambda **metrics:reporter.progress('score_model',**metrics),
                log=lambda operation,**fields:reporter.log('score_model',operation,**fields)),config,snapshot['as_of'])
        from .diagnostics import ranking_comparison
        ranking=ranking_comparison(conn);conn.commit()
        reporter.done('score_model',predictions=count,message='Duration includes temporary materialization, SHAP generation and staged prediction persistence.')
        reporter.done('shap',timing_known=False,message='Measured within scoring; raw-margin embedding contributions retained')
        if source_sha256()!=code_sha:raise ContractError('Predictor source changed during execution; no publication')
        pending_cleanup={}
        with reporter.span('publication'):
            counts=publish(conn,config,incumbent,source_hash,backup_directory=directory,pending_metrics=pending_cleanup)
        reporter.log('publication','pending_reconciled',**pending_cleanup)
        reporter.done('publication',**pending_cleanup)
        try:
            with reporter.span('verification'):
                if verify(conn,config)!=counts:raise ContractError('Post-commit population mismatch')
                conn.commit()
        except Exception:
            raise ContractError('Publication committed but final verification is incomplete; run read-only verify, not an automatic workload retry') from None
        reporter.done('verification',verified_vectors=sum(counts.get(k,0) for k in ('media_embeddings','watch_embeddings','user_embeddings')))
        reporter.done('shap',timing_known=False,contexts=counts.get('shap_prediction_context',0),
            contributions=counts.get('shap_impact',0),message='Measured within scoring; raw-margin embedding contributions retained')
        result=dict(verified=True,run_id=config['workload_id'],promotion_id=config['workload_id'],
            feature_space_id=config['feature_space_id'],model_sha256=model_hash,source_sha256=code_sha,software_versions=config['software_versions'],counts=counts,summary=summary,
            evaluation=evaluation,ranking_comparison=ranking,predictive_seconds=time.monotonic()-started)
        result['pending_inference']=dict(durably_persisted=pending.persisted,persistence_seconds=pending.persistence_seconds,
            pending_lookup_seconds=pending.lookup_seconds,**pending_cleanup)
        if refresh_metrics:
            result['metadata_refresh']=refresh_metrics
        # Normal outputs are aggregate-only. Owner/title training manifests remain in DB.
        from .progress import labeling_status,labeling_metrics
        def labeling_output(value):
            reporter.log('semantic_labels','labeling',data=value)
            reporter.progress('semantic_labels',**labeling_metrics(value))
        with reporter.span('semantic_labels'):
            if label:
                from api.services.pipeline_labeling import run_after_publication
                result['semantic_labeling']=run_after_publication(result,output=labeling_output)
            else:result['semantic_labeling']=dict(status='skipped',reason='Explicitly disabled for this execution')
        labeling=result['semantic_labeling']
        reporter.emit('semantic_labels',labeling_status(labeling['status']),
            message=labeling.get('reason') or labeling.get('stop_reason'),**labeling_metrics(labeling))
        # Optional diagnostics/retention cannot reclassify a committed predictor.
        try:
            from .history import prune
            result['history_pruned']=prune(conn);conn.commit()
        except Exception:
            try:conn.rollback()
            except Exception:pass
            result['history_maintenance']='Deferred; predictor remains verified'
        # Keep current and one previous model, plus one ordinary last-good backup.
        keep={model_hash}
        if incumbent and incumbent.get('model_path'):keep.add(incumbent['model_sha256'])
        try:
            for path in directory.glob('*.joblib'):
                if path.stem not in keep:path.unlink()
            (directory/'latest-evaluation.json').write_text(json.dumps(result,indent=2,sort_keys=True))
        except OSError:
            result['artifact_housekeeping']='Publication succeeded; local report/retention maintenance requires attention'
        return result

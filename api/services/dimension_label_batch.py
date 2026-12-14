"""Manual, resumable Gemma 2 labeling using the original contrastive prompts."""
import argparse
from contextlib import closing, contextmanager
from dataclasses import asdict
from functools import partial
import hashlib
import json
import math
import os
from uuid import uuid4

from psycopg2.extras import Json, RealDictCursor

from api.db.connection import connect_db
from api.services.dimension_governance import dimension_review_guard, record_assessment
from api.services.dimension_config import get_active_config, semantic_media_range, require_semantic_media, feature_groups
from api.services.dimension_labeling import Evidence, current_context, compatible_label_sql
from api.services.labeling_costs import (Pricing, UsageLedger, BudgetExceeded, LabelingError, failure_diagnostic,
                                       failure_signature, forecast, usage_report, pricing_for_model)


def emit(value):
    print(json.dumps(value,default=str,sort_keys=True),flush=True)


def prompt_hash(prompt):
    import gpt_utils as gpt
    return hashlib.sha256((gpt.SYSTEM_PROMPT+'\n'+prompt['prompt_text']).encode()).hexdigest()


def validate_sample_counts(result, prompt):
    """A model's coverage denominator must describe the examples actually sent."""
    import gpt_utils as gpt
    notes=[]
    for prefix,items,count_field,percent_field in (
        ('high','positive_items','coverage_high_count','coverage_high_percent'),
        ('low','negative_items','coverage_low_overlap_count','coverage_low_overlap_percent')):
        if items not in prompt:
            continue
        size=len(prompt[items]);total=result.get('coverage_'+prefix+'_total');count=result.get(count_field);percent=result.get(percent_field)
        if (total!=size or type(count) is not int or not 0<=count<=size or not size
            or type(percent) is not int or abs(percent-round(100*count/size))>1):
            notes.append('Reported '+prefix.upper()+' coverage did not match the supplied examples/counts')
    if notes:
        return dict(result,label=gpt.UNCLEAR_LABEL,label_confidence='unclear',label_type='unclear',
                    validation_status='invalid',sample_count_mismatch=True,validation_notes=list(result.get('validation_notes',[]))+notes)
    return result


@contextmanager
def batch_lock():
    """Share the daily pipeline lock; never alter or invoke its schedule."""
    import fcntl
    from api.services.pipeline_service import get_pipeline_lock_path, try_acquire_pipeline_lock
    inherited = os.getenv('PLEXINTEL_LABELING_LOCK_FD')
    if inherited:
        fd = int(inherited)
        actual,expected = os.fstat(fd),get_pipeline_lock_path().stat()
        if (actual.st_dev,actual.st_ino)!=(expected.st_dev,expected.st_ino):
            raise ValueError('Invalid inherited labeling lock')
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield  # The parent owns/relinquishes this shared open-file-description lock.
        return
    lock = try_acquire_pipeline_lock(source='manual-dimension-labeling')
    if lock is None:
        raise ValueError('A pipeline or labeling batch is already running; retry later')
    try:
        yield
    finally:
        lock.release()


def candidates(conn, evidence, *, output=None, args=None, attempt_counts=None, exclude_dimensions=()):
    ctx = evidence.context
    start, end = semantic_media_range(ctx)
    with conn.cursor() as cur:
        cur.execute('''SELECT s.dimension,SUM(ABS(s.shap_value)) AS priority
            FROM shap_impact s JOIN shap_prediction_context context
                ON context.username=s.user_id AND context.rating_key=s.rating_key
            JOIN recommendations r ON r.username=context.username AND r.rating_key=context.rating_key
                AND r.scored_at=context.scored_at
            WHERE context.config_id=%s AND context.model_version=%s
                AND s.dimension >= %s AND s.dimension < %s AND s.shap_value::text NOT IN ('NaN','Infinity','-Infinity')
            GROUP BY s.dimension
            ORDER BY priority DESC,s.dimension''',(ctx['config_id'],ctx['model_sha256'],start,end))
        ranked = [r[0] for r in cur.fetchall()]
        cur.execute('''SELECT dimension FROM embedding_dimension_admin WHERE config_id=%s AND paused''',(ctx['config_id'],))
        paused = {r[0] for r in cur.fetchall()}
        cur.execute('''SELECT saved.dimension,COALESCE(saved.needs_review,false)
                AND (saved.next_review_at IS NULL OR saved.next_review_at<=now()) AS review_due
            FROM embedding_labels saved JOIN embedding_feature_config c ON c.active
            WHERE NULLIF(BTRIM(saved.label),'') IS NOT NULL AND '''+compatible_label_sql())
        saved_rows=cur.fetchall()
        completed = {r[0] for r in saved_rows}
        review_due = {r[0] for r in saved_rows if r[1]}
        cur.execute('''SELECT DISTINCT ON (dimension) dimension,result->>'prompt_sha256' FROM embedding_dimension_assessments
            WHERE config_id=%s AND outcome='abstained' AND result->'provenance'->>'feature_space_id'=%s
            ORDER BY dimension,assessment_id DESC''',(ctx['config_id'],ctx['feature_space_id']))
        abstained = dict(cur.fetchall())
    eligible,ineligible = [],dict(paused=sum(start <= d < end for d in paused),insufficient_contrast=0,labeling_scope='media_only')
    rows=[dict(dimension=dimension,side='media',
        completed=dimension in completed,review_due=dimension in review_due,abstained=False)
        for dimension in ranked if start <= dimension < end and dimension not in paused and dimension not in exclude_dimensions]
    # Explicit forecasts retain full coverage. Real batches only construct the
    # exact same prompts until enough admissible dimensions have been found.
    bounded=args is not None and args.dimension is None and not args.dimensions
    if bounded:
        args.evidence_scope='selected_batch'
        scan_args=argparse.Namespace(**dict(vars(args),all_remaining=True))
        rows=choose(rows,scan_args)
    prepared=0
    for row in rows:
        dimension=row['dimension'];prepared+=1
        prompt = evidence.prompt(dimension)
        if bounded and prepared%16==0:
            (output or emit)(dict(preparing_prompts=prepared,ranked_dimensions=len(ranked),
                eligible_selected=len(eligible),batch_limit=args.limit))
        if prompt['skipped_reason']:
            ineligible['insufficient_contrast'] += 1
            continue
        row.update(prompt=prompt,abstained=abstained.get(dimension)==prompt_hash(prompt))
        if bounded and not choose([row],scan_args):continue
        if attempt_counts is not None and attempt_counts.get((dimension,prompt_hash(prompt)),0)>=args.max_attempts:
            continue
        eligible.append(row)
        if bounded and prepared%16!=0 or not bounded and prepared%128==0:
            (output or emit)(dict(preparing_prompts=prepared,ranked_dimensions=len(ranked),
                eligible_selected=len(eligible),**(dict(batch_limit=args.limit) if bounded else {})))
        if bounded and not args.all_remaining and len(eligible)>=args.limit:break
    if bounded:ineligible.update(prepared_prompts=prepared,ranked_dimensions=len(ranked),evidence_scope='selected_batch')
    return eligible,ineligible


def choose(eligible, args):
    if args.dim_type == 'user':
        raise ValueError('User/watch dimensions are historical only; new semantic evaluation is media-only')
    dimensions = args.dimensions or ([args.dimension] if args.dimension is not None else [])
    def scope(row):
        return row['side']=='media'
    if dimensions:
        lookup = {r['dimension']:r for r in eligible}
        invalid = [d for d in dimensions if d not in lookup or not scope(lookup[d])]
        if invalid:
            raise ValueError('Selected dimensions have no eligible current-feature-space contrast, are paused, or fall outside scope: '+str(invalid))
        rows = [lookup[d] for d in dict.fromkeys(dimensions)]
    else:
        rows = [r for r in eligible if scope(r)]
    if not args.regenerate and args.selection_mode!='review':
        rows = [r for r in rows if (args.selection_mode=='eligible' and r.get('review_due'))
                or (not r['completed'] and not r['abstained'])]
        if args.selection_mode=='eligible':rows.sort(key=lambda r:bool(r.get('review_due')))
    if args.selection_mode=='review' and not dimensions:
        rows = [r for r in rows if r['completed']]
    return rows if args.all_remaining else rows[:args.limit]


def workload_forecast(eligible, selected, pricing, args, observations):
    import gpt_utils as gpt
    args.max_output_tokens=gpt.label_output_limit(args.max_output_tokens)
    unfinished=lambda r:r.get('review_due') or (not r['completed'] and not r['abstained'])
    if any(r['side'] != 'media' for r in selected):
        raise ValueError('Only media dimensions can be forecast for future labeling')
    remaining = [r for r in eligible if r['side']=='media' and unfinished(r)]
    common = dict(system=gpt.SYSTEM_PROMPT,output_limit=args.max_output_tokens,attempts=args.max_attempts,observations=observations)
    counts = {}
    for side in ('media','user'):
        rows = [r for r in eligible if r['side']==side] if side=='media' else []
        counts[side] = dict(inventory=getattr(args,'labeling_inventory',{}).get(side),labeling_scope='eligible' if side=='media' else 'historical_only',eligible=len(rows) if side=='media' else 0,already_labeled=sum(r['completed'] and not r.get('review_due',False) for r in rows),
            review_due=sum(bool(r.get('review_due')) for r in rows),
            completed_abstentions=sum(r['abstained'] and not r['completed'] for r in rows),
            remaining=sum(bool(unfinished(r)) for r in rows))
    scoped=getattr(args,'evidence_scope',None)=='selected_batch'
    return dict(interpretation_model=args.label_model,label_provider=args.label_provider,
                evidence_scope='selected_batch' if scoped else 'full_inventory',
                model_source=getattr(args,'model_source','explicit invocation'),
                counts=counts,selected_batch=forecast(selected,pricing,**common),
                all_remaining=None if scoped else forecast(remaining,pricing,**common))


def persist_result(conn, context, row, result, model, *, regenerate=False, source='manual-batch'):
    import batch_label_embeddings as original
    dimension = row['dimension']
    require_semantic_media(context, dimension)
    if row['side'] != 'media': raise ValueError('Only media labeling can be saved')
    with conn.cursor() as cur:
        if current_context(conn)!=context:
            raise ValueError('Production provenance changed during labeling; candidate not saved')
        before = original.get_existing_label_row(cur,dimension)
        cur.execute('SELECT config_id,feature_space_id,contract_hash,encoder_digest FROM embedding_labels WHERE dimension=%s',(dimension,))
        previous = cur.fetchone()
        incompatible = previous is not None and tuple(previous)!=(context['config_id'],context['feature_space_id'],context['contract_hash'],context['encoder_digest'])
        saved,outcome = original.save_label_result(cur,dimension,result,review_mode=regenerate or incompatible,dim_type=row['side'],
            minimum_label_coverage_percent=row['prompt'].get('minimum_label_coverage_percent',original.MINIMUM_LABEL_COVERAGE_PERCENT),
            maximum_low_overlap_percent=row['prompt'].get('maximum_low_overlap_percent',original.MAXIMUM_LOW_OVERLAP_PERCENT))
        if saved:
            cur.execute('''UPDATE embedding_labels SET config_id=%s,feature_space_id=%s,contract_hash=%s,
                encoder_digest=%s,interpretation_model=%s,needs_review=needs_review OR %s WHERE dimension=%s''',
                (context['config_id'],context['feature_space_id'],context['contract_hash'],context['encoder_digest'],model,
                 result.get('validation_status')=='needs_review',dimension))
        elif result.get('label')==original.UNCLEAR_LABEL:
            outcome = 'abstained'
        record_assessment(cur,dimension,source=source,provider='ollama',model=model,
            prompt=dict(row['prompt'],provenance=context),result=result,saved=saved,outcome=outcome,
            before=before,after=original.get_existing_label_row(cur,dimension))
    conn.commit()
    return saved,outcome


def execute(conn, evidence, eligible, selected, pricing, args, prediction, *, output=None):
    import gpt_utils as gpt
    notify=output or emit
    ctx = evidence.context
    for row in selected:
        require_semantic_media(ctx, row['dimension'])
        if row['side'] != 'media': raise ValueError('Only media labeling can be executed')
    manual=not bool(getattr(args,'automation',None))
    if manual:
        from api.services.pipeline_labeling import limits,SCOPE,check_allowance
        from api.services.labeling_costs import cumulative_usage
        caps=limits(conn,automatic=False)
        check_allowance(conn,caps)
        args.budget_usd=min(args.budget_usd,caps['budget_usd']) if args.budget_usd is not None else caps['budget_usd']
        prompts={str(r['dimension']):prompt_hash(r['prompt']) for r in selected}
        args.automation=dict(scope=SCOPE,feature_space_id=ctx['feature_space_id'],
            prompts=prompts,max_attempts=args.max_attempts,limits=partial(limits,automatic=False))
        prediction=dict(prediction,automation_scope=SCOPE,automation_prompts=prompts)
        sink=notify
        def notify(value):
            value=dict(value,limits=caps)
            with conn.cursor() as cur:
                cur.execute('SAVEPOINT labeling_cli_usage')
                try:value['cumulative_usage']=cumulative_usage(conn,SCOPE)
                except Exception:cur.execute('ROLLBACK TO SAVEPOINT labeling_cli_usage')
                finally:cur.execute('RELEASE SAVEPOINT labeling_cli_usage')
            sink(value)
    batch_id = str(uuid4())
    with conn.cursor() as cur:
        cur.execute('''INSERT INTO embedding_label_batches(batch_id,config_id,feature_space_id,model,dimensions,forecast,pricing,budget_usd)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''',(batch_id,ctx['config_id'],ctx['feature_space_id'],args.label_model,
            Json([r['dimension'] for r in selected]),Json(prediction),Json(asdict(pricing)),args.budget_usd))
    conn.commit()
    automation=getattr(args,'automation',None)
    assessment_source='manual-batch' if manual else 'daily-pipeline'
    ledger = UsageLedger(conn,batch_id,pricing,args.budget_usd,**({'automation':automation} if automation else {}))
    summary = dict(batch_id=batch_id,selected=len(selected),assessed=0,reviews=0,successes=0,failures=0,abstentions=0,skipped=0)
    side_completed = dict(media=0,user=0)
    status = 'completed'
    refined = False
    started = []
    previous_failure=None;consecutive_failures=0
    interruption=None
    try:
        for position,row in enumerate(selected,1):
            dimension = row['dimension']
            request_count_before=len(started)
            with conn.cursor() as cur,dimension_review_guard(cur,dimension) as allowed:
                if not allowed:
                    summary['skipped'] += 1
                    continue
                observations = ledger.observations(ctx['config_id'],args.label_model)
                if observations and not refined:
                    notify(dict(forecast_refined_after_measurements=workload_forecast(eligible,selected[position-1:],pricing,args,observations)))
                    refined = True
                def before(attempt):
                    require_semantic_media(ctx, dimension)
                    if row['side'] != 'media': raise ValueError('Only media labeling can be submitted')
                    if current_context(conn)!=ctx:
                        raise ValueError('Production identity changed; no further cloud requests')
                    started.append(ledger.start(dimension,row['side'],attempt,row['prompt']['prompt_text'],gpt.SYSTEM_PROMPT,
                        args.max_output_tokens,observations.get(row['side'],{}).get('input_ratio',1.0)))
                    notify(dict(event='request_started',batch_id=batch_id,dimension=dimension,side=row['side'],
                        request_id=started[-1],call_attempt=attempt,usage=usage_report(conn,batch_id)['combined']))
                def finish(attempt,usage,error):
                    ledger.finish(started[-1],usage,error)
                    notify(dict(event='request_finished',batch_id=batch_id,dimension=dimension,side=row['side'],
                        request_id=started[-1],call_attempt=attempt,usage=usage_report(conn,batch_id)['combined']))
                try:
                    result = gpt.call_llm_for_label_result(row['prompt']['prompt_text'],provider='ollama',model=args.label_model,
                        dimension_mode=row['side'],max_retries=args.max_attempts,max_output_tokens=args.max_output_tokens,
                        before_attempt=before,attempt_callback=finish)
                    result=validate_sample_counts(result,row['prompt'])
                    if result.get('sample_count_mismatch'):
                        raise LabelingError('LABEL_COVERAGE_MISMATCH','label_validation','Reported coverage does not match the examples sent.')
                except BudgetExceeded as exc:
                    status = 'budget_stopped'
                    summary['stop_reason']=str(exc)
                    notify(dict(event='budget_stop',batch_id=batch_id,next_dimension=dimension,consumed_estimated_usd=ledger.total_cost()))
                    break
                except Exception as exc:
                    summary['failures'] += 1
                    diagnostic=failure_diagnostic(exc)
                    if len(started)>request_count_before:
                        # A post-parse sample-count check can fail after token
                        # metering was committed. Retain its usage and classify
                        # the latest attempt consistently with the assessment.
                        cur.execute("UPDATE embedding_label_requests SET status='failed',error_code=%s WHERE request_id=%s AND status='succeeded'",
                                    (diagnostic['code'],started[-1]))
                    signature=failure_signature(diagnostic)
                    consecutive_failures=consecutive_failures+1 if signature==previous_failure else 1
                    previous_failure=signature
                    result = dict(processing_error=True,validation_status='invalid',label=gpt.UNCLEAR_LABEL,batch_id=batch_id,
                        error_code=diagnostic['code'],error_diagnostics=diagnostic,provenance=ctx,prompt_sha256=prompt_hash(row['prompt']))
                    outcome='provider_error' if diagnostic['category']=='provider' else 'response_error'
                    record_assessment(cur,dimension,source=assessment_source,provider='ollama',model=args.label_model,
                        prompt=dict(row['prompt'],provenance=ctx),result=result,saved=False,outcome=outcome,before=None,after=None)
                    conn.commit()
                    summary['assessed']+=1
                    summary['reviews']+=bool(row['completed'])
                    notify(dict(progress=position,total=len(selected),dimension=dimension,outcome=outcome,error=diagnostic,
                        **{k:summary[k] for k in ('assessed','reviews','successes','failures','abstentions','skipped')},
                        usage=usage_report(conn,batch_id)['combined']))
                    if consecutive_failures>=args.fail_fast_threshold:
                        status='systemic_failure_stopped'
                        summary.update(systemic_failure=diagnostic,consecutive_identical_failures=consecutive_failures,
                                       unprocessed_dimensions=[r['dimension'] for r in selected[position:]])
                        notify(dict(event='systemic_failure_stop',batch_id=batch_id,error=diagnostic,
                                  consecutive_identical_failures=consecutive_failures,unprocessed=len(selected)-position))
                        break
                    continue
                previous_failure=None;consecutive_failures=0
                result.update(provenance=ctx,prompt_sha256=prompt_hash(row['prompt']),batch_id=batch_id)
                review=bool(row['completed'])
                if args.save_label:
                    saved,outcome = persist_result(conn,ctx,row,result,args.label_model,
                        regenerate=args.regenerate or args.selection_mode=='review' or bool(row.get('review_due')),source=assessment_source)
                else:
                    saved,outcome = False,'candidate_not_saved'
                    record_assessment(cur,dimension,source=assessment_source,provider='ollama',model=args.label_model,
                        prompt=dict(row['prompt'],provenance=ctx),result=result,saved=False,outcome=outcome,before=None,after=None)
                    conn.commit()
                if result.get('label')==gpt.UNCLEAR_LABEL:
                    summary['abstentions'] += 1
                    side_completed[row['side']] += 1
                    if args.save_label:row.update(abstained=True,review_due=False)
                elif saved or not args.save_label:
                    summary['successes'] += 1
                    side_completed[row['side']] += 1
                    if saved:row.update(completed=True,review_due=False)
                else:
                    summary['skipped'] += 1
                summary['assessed']+=1
                summary['reviews']+=review
                usage = usage_report(conn,batch_id)
                notify(dict(progress=position,total=len(selected),dimension=dimension,outcome=outcome,
                          tokens=usage['combined'],**{k:summary[k] for k in ('assessed','reviews','successes','failures','abstentions','skipped')}))
    except BaseException as exc:
        interruption=exc
        status = 'interrupted'
        raise
    finally:
        conn.rollback()
        if status=='completed' and summary['failures']:
            status='completed_with_errors' if summary['successes'] or summary['abstentions'] else 'failed'
        summary['status']=status
        summary['unprocessed']=max(0,summary['selected']-sum(summary[k] for k in ('successes','failures','abstentions','skipped')))
        usage = usage_report(conn,batch_id)
        count = summary['successes']+summary['abstentions']
        summary.update(usage=usage['combined'],average_tokens_per_completed_dimension=(usage['combined']['input_tokens']+usage['combined']['output_tokens'])/count if count else None,
            average_estimated_cost_per_completed_dimension=usage['combined']['estimated_cost_usd']/count if count else None,
            forecast_cost_variance_usd=usage['combined']['estimated_cost_usd']-prediction['selected_batch']['combined']['expected']['cost_usd'],
            updated_cost_to_finish=workload_forecast(eligible,[],pricing,args,ledger.observations(ctx['config_id'],args.label_model))['all_remaining'])
        summary['averages_by_side'] = {side:dict(completed_dimensions=side_completed[side],
            estimated_cost_per_completed_dimension=usage[side]['estimated_cost_usd']/side_completed[side] if side_completed[side] else None,
            known_tokens_per_completed_dimension=usage[side]['total_tokens']/side_completed[side] if side_completed[side] else None,
            token_totals_are_complete=usage[side]['token_totals_are_complete']) for side in ('media','user')}
        summary['variance_scope'] = 'Entire selected-batch forecast; partial/interrupted batches are not a like-for-like completion comparison'
        with conn.cursor() as cur:
            cur.execute('UPDATE embedding_label_batches SET status=%s,summary=%s,completed_at=now() WHERE batch_id=%s',(status,Json(summary),batch_id))
        conn.commit()
        if interruption is not None:interruption.labeling_summary=dict(summary)
        notify(dict(final_status=status,**summary))
    return summary


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dry-run','--dry_run',action='store_true')
    p.add_argument('--label','--gpt_label',action='store_true')
    p.add_argument('--save-label','--save_label',action='store_true')
    p.add_argument('--dim-type','--dim_type',choices=['media','user','all'],default='all')
    p.add_argument('--limit',type=int,default=25)
    p.add_argument('--top-n','--top_n',type=int,default=None,help='Candidate examples per HIGH/LOW tail; default uses existing labeling setting')
    p.add_argument('--all',dest='all_remaining',action='store_true',help='All remaining eligible dimensions in the requested scope')
    p.add_argument('--dimension',type=int)
    p.add_argument('--dimensions',nargs='+',type=int)
    p.add_argument('--regenerate','--refresh_existing','--includeLabeled',action='store_true')
    p.add_argument('--selection-mode','--selection_mode',choices=['importance','eligible','review'],default='importance')
    p.add_argument('--label-provider','--label_provider',default=None,choices=['ollama'],help='Default: Label Provider in Setup')
    p.add_argument('--label-model','--label_model',default=None,help='Default: Ollama Label Model in Setup')
    p.add_argument('--budget-usd',type=float)
    p.add_argument('--max-output-tokens',type=int,default=None,help='Default: Label response token limit in Setup (1024)')
    p.add_argument('--max-attempts',type=int,default=3)
    p.add_argument('--fail-fast-threshold',type=int,default=3,help='Stop after this many consecutive identical failures')
    p.add_argument('--input-price',type=float,default=None,help='USD per million input tokens; default follows the configured model')
    p.add_argument('--cached-input-price',type=float,default=None)
    p.add_argument('--output-price',type=float,default=None)
    p.add_argument('--usage',action='store_true',help='Read accumulated usage without inference')
    p.add_argument('--batch-id')
    p.add_argument('--export-csv','--export_csv',help='Read-only Excel CSV snapshot; optionally restrict with --batch-id UUID')
    return p


def main(argv=None):
    p = parser();args = p.parse_args(argv)
    if args.export_csv is not None:
        if not args.export_csv.strip():
            p.error('--export-csv requires a filename')
        if args.label or args.save_label or args.regenerate or args.usage:
            p.error('--export-csv is read-only; omit --label, --save-label, --regenerate and --usage')
        if args.batch_id is not None:
            from uuid import UUID
            try: args.batch_id=str(UUID(args.batch_id))
            except ValueError: p.error('--batch-id must be a UUID')
        from api.services.dimension_label_export import export_csv
        with closing(connect_db()) as conn:
            conn.set_session(readonly=True,isolation_level='REPEATABLE READ')
            try:
                report=export_csv(conn,args.export_csv,batch_id=args.batch_id,dim_type=args.dim_type,
                                  dimensions=args.dimensions or ([args.dimension] if args.dimension is not None else None))
            except ValueError as exc:
                p.error(str(exc))
            emit(report)
            return report
    if args.limit<1 or args.max_output_tokens is not None and not 64<=args.max_output_tokens<=4096 or not 1<=args.max_attempts<=5 or args.top_n is not None and not 1<=args.top_n<=100:
        p.error('Use a positive batch limit, 64..4096 output tokens and 1..5 attempts')
    if not 1<=args.fail_fast_threshold<=25:
        p.error('Fail-fast threshold must be between 1 and 25')
    if args.budget_usd is not None and (not math.isfinite(args.budget_usd) or args.budget_usd<0):
        p.error('Budget must be finite and nonnegative')
    if args.regenerate and not (args.dimension is not None or args.dimensions):
        p.error('Regeneration requires explicitly selected --dimension or --dimensions')
    with closing(connect_db()) as conn:
        if args.usage:
            conn.set_session(readonly=True)
            emit(usage_report(conn,args.batch_id));return
        import gpt_utils as gpt
        args.max_output_tokens=gpt.label_output_limit(args.max_output_tokens)
        args.model_source='CLI override' if args.label_model else 'Setup: labeling.ollama_model'
        args.label_provider,args.label_model=gpt.resolve_label_backend(args.label_provider,args.label_model)
        if args.label_provider!='ollama':
            p.error('The current-feature-space labeling workflow requires Ollama; select the Label Provider in Setup or pass --label-provider ollama')
        try:
            pricing=pricing_for_model(args.label_model,args.input_price,args.cached_input_price,args.output_price)
        except ValueError as exc:
            p.error(str(exc))
        with batch_lock():
            attempts=None
            if args.label and not args.dry_run:
                from api.services.pipeline_labeling import limits,check_allowance,_attempt_counts
                caps=limits(automatic=False)
                check_allowance(conn,caps)
                if args.budget_usd is not None and args.budget_usd<=0:
                    raise BudgetExceeded('Positive batch financial allowance required')
                attempts=_attempt_counts(conn,current_context(conn))
                conn.rollback()
            conn.set_session(readonly=True,isolation_level='REPEATABLE READ')
            with conn.cursor() as cur:
                config = get_active_config(cur)
            if args.dim_type == 'user': p.error('User/watch dimensions are historical only; new semantic evaluation is media-only')
            for dimension in args.dimensions or ([args.dimension] if args.dimension is not None else []):
                try: require_semantic_media(config, dimension)
                except ValueError as exc: p.error(str(exc))
            args.labeling_inventory = dict(media=semantic_media_range(config)[1]-semantic_media_range(config)[0],
                                           user=sum(g['width'] for g in feature_groups(config) if g['name']=='user'))
            evidence = Evidence(conn,args.top_n)
            eligible,ineligible = candidates(conn,evidence,
                args=args if args.label and not args.dry_run else None,attempt_counts=attempts)
            selected = choose(eligible,args)
            ledger = UsageLedger(conn,'forecast-only',pricing)
            observations = ledger.observations(evidence.context['config_id'],args.label_model)
            prediction = workload_forecast(eligible,selected,pricing,args,observations)
            emit(dict(forecast=prediction,ineligible=ineligible,provenance=evidence.context,
                      selected_dimensions=[r['dimension'] for r in selected],cloud_requests_started=0))
            conn.rollback()
            if args.dry_run or not args.label or not selected:
                return prediction
            conn.set_session(readonly=False,isolation_level='READ COMMITTED')
            result=execute(conn,evidence,eligible,selected,pricing,args,prediction)
            if result['status'] in ('failed','completed_with_errors','systemic_failure_stopped'):
                raise SystemExit(1)
            return result


if __name__=='__main__':
    main()

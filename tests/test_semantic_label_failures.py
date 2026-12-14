"""Fictional responses only; no cloud or private viewing evidence in tests."""
from contextlib import nullcontext
import json
from unittest.mock import Mock, call

import pytest
import requests

import gpt_utils as gpt
from api.services import dimension_label_batch as batch, pipeline_labeling as auto
from api.services.labeling_costs import (LabelingError, Pricing, cumulative_usage, estimate_input,
                                       failure_diagnostic, forecast, usage_report)
from tests.test_semantic_labeling import context_fixture, response, sql_db


def ollama_payload(value, **metadata):
    payload=dict(model='gemma4:31b-cloud',done=True,done_reason='stop',response=value,
                 prompt_eval_count=1000,prompt_eval_cached_count=40,eval_count=250)
    return payload | metadata


def incomplete_payload():
    payload=response()
    del payload['coverage_high_percent'],payload['coverage_low_total']
    return ollama_payload('```json\n'+json.dumps(payload)+'\n```')


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setattr(gpt,'_resolve_ollama_model_name',lambda model:model)
    monkeypatch.setattr(gpt,'label_ollama_endpoint',lambda:('https://example.invalid',{}))
    mock=Mock(status_code=200)
    post=Mock(return_value=mock);monkeypatch.setattr(gpt.requests,'post',post)
    def reply(value,**metadata):
        prompt=metadata.pop('_prompt','fictional HIGH LOW')
        mock.json.return_value=ollama_payload(value,**metadata)
        return gpt._call_ollama_for_label_result(prompt,'gemma4:31b-cloud',strict_json=True,on_usage=lambda data:None)
    return reply,post,mock


@pytest.mark.parametrize('fenced',[False,True])
def test_valid_contract_accepts_one_json_markdown_envelope(cloud,fenced):
    reply,_,_=cloud;raw=json.dumps(response())
    result=reply('```json\n'+raw+'\n```' if fenced else raw)
    assert result['label']=='workplace rivalries' and result['validation_status']=='valid'
    assert result['response_diagnostics']['response_envelope']==('markdown_json_fence' if fenced else 'plain_json')


def test_legacy_aliases_and_lossless_numbers_keep_canonical_contract(cloud):
    reply,_,_=cloud;payload=response()
    payload['confidence']=payload.pop('label_confidence').upper()
    payload['label_type']=payload.pop('proposed_label_type')
    payload['coverage_high_count']=6.0
    result=reply(json.dumps(payload))
    assert result['label_confidence']=='high' and type(result['coverage_high_count']) is int
    assert set(result['response_diagnostics']['normalized_fields'])>={'label_confidence','proposed_label_type','coverage_high_count'}


@pytest.mark.parametrize('field,value',[('coverage_high_count','6'),('coverage_high_count',5.5),('coverage_high_count',True),
    ('coverage_high_percent',False),('coverage_high_percent',101),('coverage_high_total',-1),('evidence',{}),
    ('label_confidence','unsupported'),('label',[])])
def test_wrong_types_and_ranges_remain_errors(cloud,field,value):
    reply,_,_=cloud;payload=response();payload[field]=value
    with pytest.raises(LabelingError) as caught:reply(json.dumps(payload))
    detail=failure_diagnostic(caught.value)
    assert detail['code']=='INVALID_JSON_TYPES' and field in detail['details']['invalid_fields']


def test_missing_fields_are_not_filled_or_misreported_as_provider_errors(cloud):
    reply,_,_=cloud;payload=response();del payload['coverage_high_total']
    with pytest.raises(LabelingError) as caught:reply(json.dumps(payload))
    error=failure_diagnostic(caught.value)
    assert error['code']=='MISSING_JSON_FIELDS' and error['category']=='json_schema'
    assert error['details']['missing_fields']==['coverage_high_total']


@pytest.mark.parametrize('raw',['private viewing details','```json\n{"label":\n```','{} {}','[{}]'])
def test_invalid_json_diagnostics_never_contain_response_text(cloud,raw):
    reply,_,_=cloud
    with pytest.raises(LabelingError) as caught:reply(raw)
    diagnostic=failure_diagnostic(caught.value)
    assert raw not in json.dumps(diagnostic)
    assert diagnostic['code'] in ('INVALID_JSON_SYNTAX','INVALID_JSON_TYPES')


def test_complete_json_with_length_stop_is_still_truncation(cloud):
    reply,_,_=cloud
    with pytest.raises(LabelingError) as caught:reply(json.dumps(response()),done_reason='length',eval_count=1024)
    error=failure_diagnostic(caught.value)
    assert error['code']=='OUTPUT_TRUNCATED' and error['details']['output_token_limit']==1024


def test_cloud_self_correction_can_only_recover_consistent_abstention(cloud):
    reply,_,_=cloud;first=response();first.update(coverage_low_overlap_count=3,coverage_low_overlap_percent=75)
    second=response();second.update(label=gpt.UNCLEAR_LABEL,label_confidence='unclear',proposed_label_type='unclear',
        coverage_high_count=0,coverage_high_total=0,coverage_high_percent=0,coverage_low_overlap_count=0,coverage_low_total=0,coverage_low_overlap_percent=0)
    raw='```json\n'+json.dumps(first)+'\n```\nWait: use the required quality threshold.\n```json\n'+json.dumps(second)+'\n```'
    result=reply(raw,_prompt='HIGH examples in this prompt = 6; LOW examples in this prompt = 4.')
    assert result['label']==gpt.UNCLEAR_LABEL and result['coverage_low_overlap_percent']==75
    assert result['response_diagnostics']['usable_label_recovered'] is False
    checked=batch.validate_sample_counts(result,dict(positive_items=[{}]*6,negative_items=[{}]*4))
    assert not checked.get('sample_count_mismatch')


def test_multiple_answers_never_recover_positive_or_conflicting_labels(cloud):
    reply,_,_=cloud;first=response();second=response();second['label']='fictional alternative'
    raw='```json\n'+json.dumps(first)+'\n```\nAnother answer:\n```json\n'+json.dumps(second)+'\n```'
    with pytest.raises(LabelingError) as caught:reply(raw,_prompt='HIGH examples in this prompt = 6; LOW examples in this prompt = 4.')
    assert caught.value.code=='MULTIPLE_JSON_OBJECTS'
    # Two reports with matching totals cannot silently select differing counts,
    # even when the quality gate would turn both proposed labels into abstentions.
    first.update(coverage_low_overlap_count=3,coverage_low_overlap_percent=75)
    second.update(coverage_low_overlap_count=4,coverage_low_overlap_percent=100)
    raw='```json\n'+json.dumps(first)+'\n```\n```json\n'+json.dumps(second)+'\n```'
    with pytest.raises(LabelingError):reply(raw,_prompt='HIGH examples in this prompt = 6; LOW examples in this prompt = 4.')


def test_http_and_incomplete_errors_are_distinct(cloud):
    reply,_,mock=cloud
    with pytest.raises(LabelingError) as caught:reply(json.dumps(response()),done=False)
    assert caught.value.code=='INCOMPLETE_RESPONSE'
    mock.status_code=401
    with pytest.raises(LabelingError) as caught:reply('{}')
    assert caught.value.code=='HTTP_401' and caught.value.transient is False


@pytest.mark.parametrize('bad_payload,error_code',[
    (incomplete_payload(),'MISSING_JSON_FIELDS'),
    (ollama_payload('{"label":'),'INVALID_JSON_SYNTAX'),
    (ollama_payload(json.dumps(dict(response(),coverage_low_total='four'))),'INVALID_JSON_TYPES'),
])
def test_in_call_retry_requires_a_new_valid_response(monkeypatch,cloud,bad_payload,error_code):
    _,post,http=cloud
    valid=ollama_payload(json.dumps(response()),eval_count=230)
    http.json.side_effect=[bad_payload,valid]
    sleep,before,after=Mock(),Mock(),Mock()
    monkeypatch.setattr(gpt.time,'sleep',sleep)

    result=gpt.call_llm_for_label_result('fictional',provider='ollama',model='gemma4:31b-cloud',
        max_output_tokens=1024,before_attempt=before,attempt_callback=after)

    assert result['label']=='workplace rivalries' and result['validation_status']=='valid'
    assert post.call_count==2 and before.call_args_list==[call(1),call(2)]
    first_attempt,first_usage,error=after.call_args_list[0].args
    assert first_attempt==1 and first_usage==bad_payload
    assert error.code==error_code and error.transient is True
    assert after.call_args_list[1]==call(2,valid,None)
    sleep.assert_called_once_with(1.0)


@pytest.mark.parametrize('error,code',[
    (LabelingError('MODEL_NOT_FOUND','configuration','Model unavailable.'),'MODEL_NOT_FOUND'),
    (ValueError('Invalid labeling Ollama endpoint'),'LABELING_INTERNAL_ERROR'),
])
def test_deterministic_call_failure_is_not_retried(monkeypatch,error,code):
    provider=Mock(side_effect=error)
    sleep=Mock()
    monkeypatch.setattr(gpt,'_call_ollama_for_label_result',provider)
    monkeypatch.setattr(gpt.time,'sleep',sleep)
    with pytest.raises(LabelingError) as caught:
        gpt.call_llm_for_label_result('fictional',provider='ollama',model='gemma4:31b-cloud',max_output_tokens=1024)
    assert caught.value.code==code and caught.value.transient is False
    provider.assert_called_once()
    sleep.assert_not_called()


def test_transport_diagnostics_do_not_expose_request_details():
    private=requests.ConnectionError('https://private.invalid/?api_key=never-log-this')
    diagnostic=failure_diagnostic(private)
    assert diagnostic['transient'] and 'never-log-this' not in json.dumps(diagnostic)


def test_setup_limit_override_and_conservative_forecast_agree(monkeypatch,cloud):
    monkeypatch.setattr(gpt,'get_setting_value',lambda key,**kw:2048 if key=='labeling.max_output_tokens' else kw.get('default'))
    reply,post,_=cloud;reply(json.dumps(response()))
    assert post.call_args.kwargs['json']['options']['num_predict']==2048
    assert gpt.label_output_limit(1536)==1536
    with pytest.raises(ValueError):gpt.label_output_limit(0)
    rows=[dict(side='media',prompt=dict(prompt_text='fictional HIGH LOW'))]
    low=forecast(rows,Pricing(),system='fictional',output_limit=420)
    high=forecast(rows,Pricing(),system='fictional',output_limit=2048)
    assert high['combined']['high']['output_tokens']==3*2048
    assert high['combined']['high']['cost_usd']>low['combined']['high']['cost_usd']


@pytest.fixture
def run_batch(sql_db,cloud,monkeypatch):
    conn,_=sql_db;_,_,context=context_fixture()
    monkeypatch.setattr(batch,'current_context',lambda conn:context)
    monkeypatch.setattr(batch,'dimension_review_guard',lambda *a:nullcontext(True))
    monkeypatch.setattr(auto,'limits',lambda *a,**kw:dict(budget_usd=1.))
    monkeypatch.setattr(gpt.time,'sleep',Mock())
    _,post,http=cloud

    def execute(dimensions, *options, output=None):
        args=batch.parser().parse_args(['--label','--save-label','--label-model','gemma4:31b-cloud',
                                       '--max-output-tokens','1024',*options])
        rows=[dict(dimension=i,side='media',completed=False,abstained=False,
                   prompt=dict(prompt_text=f'Fictional HIGH LOW for {i}',positive_items=[{}]*6,negative_items=[{}]*4))
              for i in dimensions]
        prediction=batch.workload_forecast(rows,rows,Pricing(),args,{})
        return batch.execute(conn,Mock(context=context),rows,rows,Pricing(),args,prediction,output=output)

    return conn,post,http,execute


def test_sql_fail_fast_retains_metering_for_exhausted_dimensions(run_batch):
    conn,post,http,execute=run_batch
    http.json.return_value=incomplete_payload()
    summary=execute(range(25))
    assert summary['failures']==3 and post.call_count==9 and summary['unprocessed_dimensions']==list(range(3,25))
    with conn.cursor() as cur:
        cur.execute('SELECT status FROM embedding_label_batches');assert cur.fetchone()[0]=='systemic_failure_stopped'
        cur.execute('SELECT COUNT(*) FROM embedding_labels');assert cur.fetchone()[0]==0
        cur.execute('SELECT result FROM embedding_dimension_assessments')
        persisted=cur.fetchall()
        assert len(persisted)==3
        assert all(r[0]['error_diagnostics']['details']['missing_fields']==['coverage_high_percent','coverage_low_total']
                   for r in persisted)
    usage=usage_report(conn,summary['batch_id'])
    assert usage['combined']['output_tokens']==2250 and usage['failure_codes']=={'MISSING_JSON_FIELDS':9}
    assert usage['combined']['retries']==6


def test_sql_fail_fast_resets_after_valid_response(run_batch):
    conn,post,http,execute=run_batch
    bad=ollama_payload('{"label":')
    http.json.side_effect=[bad]*6+[ollama_payload(json.dumps(response()))]+[bad]*6
    summary=execute(range(5))
    assert summary['successes']==1 and summary['failures']==4 and post.call_count==13
    with conn.cursor() as cur:
        cur.execute('SELECT status FROM embedding_label_batches');assert cur.fetchone()[0]=='completed_with_errors'


def test_sql_sample_count_failure_is_classified_after_metering(run_batch):
    conn,post,http,execute=run_batch
    payload=dict(response(),coverage_high_total=8,coverage_high_percent=75)
    http.json.return_value=ollama_payload(json.dumps(payload),eval_count=200)
    summary=execute([0],'--fail-fast-threshold','1')
    assert summary['failures']==1 and summary['abstentions']==0
    usage=usage_report(conn,summary['batch_id'])
    assert usage['failure_codes']=={'LABEL_COVERAGE_MISMATCH':1} and usage['combined']['output_tokens']==200
    post.assert_called_once()


@pytest.mark.parametrize('prior_attempts',[0,1,2])
def test_sql_retry_exhaustion_persists_one_failure_and_continues(run_batch,prior_attempts):
    conn,post,http,execute=run_batch
    bad=incomplete_payload()
    if prior_attempts:
        http.json.return_value=bad
        assert execute([0],'--max-attempts',str(prior_attempts))['failures']==1
        post.reset_mock()

    remaining=3-prior_attempts
    http.json.side_effect=[bad]*remaining+[ollama_payload(json.dumps(response()))]
    events=[]
    summary=execute([0,1],output=events.append)

    assert post.call_count==remaining+1
    assert summary['status']=='completed_with_errors'
    assert (summary['assessed'],summary['failures'],summary['successes'],summary['unprocessed'])==(2,1,1,0)
    with conn.cursor() as cur:
        cur.execute("""SELECT dimension,outcome,result->>'error_code'
            FROM embedding_dimension_assessments WHERE result->>'batch_id'=%s ORDER BY assessment_id""",
            (summary['batch_id'],))
        assert cur.fetchall()==[(0,'response_error','MISSING_JSON_FIELDS'),(1,'inserted_missing_label',None)]

    usage=usage_report(conn,summary['batch_id'])
    attempts=usage['request_details']
    assert [(r['attempt'],r['call_attempt']) for r in attempts]==[(prior_attempts+i,i) for i in range(1,remaining+1)]+[(1,1)]
    assert summary['usage']==usage['combined']
    assert usage['combined']['retries']==remaining-1
    assert usage['combined']['cross_batch_reassessments']==int(prior_attempts>0)
    assert usage['combined']['retry_input_tokens']==1000*(remaining-1)
    assert usage['combined']['retry_output_tokens']==250*(remaining-1)
    assert usage['combined']['retry_estimated_cost_usd']==pytest.approx(sum(r['estimated_cost_usd'] for r in attempts[1:remaining]))
    for event_name in ('request_started','request_finished'):
        assert [(e['request_id'],e['call_attempt']) for e in events if e.get('event')==event_name]==[
            (r['request_id'],r['call_attempt']) for r in attempts]
    cumulative=cumulative_usage(conn,auto.SCOPE)
    assert cumulative['requests']==4 and cumulative['retries']==(1 if prior_attempts else 2)
    assert cumulative['cross_batch_reassessments']==int(prior_attempts>0)


def test_sql_retry_can_recover_and_save_one_label(run_batch):
    conn,post,http,execute=run_batch
    http.json.side_effect=[incomplete_payload(),ollama_payload(json.dumps(response()),eval_count=230)]
    summary=execute([0])
    assert summary['status']=='completed' and summary['successes']==1 and summary['failures']==0
    usage=usage_report(conn,summary['batch_id'])
    assert [r['status'] for r in usage['request_details']]==['failed','succeeded']
    assert usage['combined']['retries']==1 and usage['combined']['retry_output_tokens']==230
    with conn.cursor() as cur:
        cur.execute('SELECT outcome,saved FROM embedding_dimension_assessments')
        assert cur.fetchall()==[('inserted_missing_label',True)]


@pytest.mark.parametrize('global_cap',[False,True])
def test_sql_budget_stops_retry_before_another_request(run_batch,monkeypatch,global_cap):
    conn,post,http,execute=run_batch
    http.json.return_value=incomplete_payload()
    input_reservation=estimate_input(gpt.SYSTEM_PROMPT,'Fictional HIGH LOW for 0')['high']
    one_reservation=Pricing().cost(input_reservation,1024)
    budget=one_reservation*1.5
    if global_cap:
        monkeypatch.setattr(auto,'limits',lambda *a,**kw:dict(budget_usd=budget))
        summary=execute([0,1])
        assert 'Cumulative labeling financial allowance' in summary['stop_reason']
    else:
        summary=execute([0,1],'--budget-usd',str(budget))
        assert 'Budget would be exceeded' in summary['stop_reason']
    post.assert_called_once()
    assert summary['status']=='budget_stopped' and summary['unprocessed']==2
    usage=usage_report(conn,summary['batch_id'])
    assert usage['requests']==1 and usage['combined']['retries']==0
    assert usage['combined']['estimated_cost_usd']==pytest.approx(one_reservation)
    assert usage['failure_codes']=={'MISSING_JSON_FIELDS':1}

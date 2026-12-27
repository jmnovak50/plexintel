"""Two real processes with synthetic OAuth and upstream fixtures. No external listeners."""
import asyncio
from contextlib import contextmanager
import multiprocessing
from unittest.mock import patch

from api.services import historical_windows as history, watch_analytics as wa
from tests.test_mcp_visual import wire
from tests.test_tracearr_client import ADMIN, END, config, event, metadata, mock, tc


def _serve(channel, cfg):
    async def run():
        finish = asyncio.Event()
        starts = 0

        async def fetch(settings, bounds, check):
            nonlocal starts
            starts += 1
            await check()
            await finish.wait()
            await check()
            return history.Batch(bounds, [[tc.Play.model_validate(event())]], END, 1, 1000)

        with (patch.object(wa, 'read_local', return_value=[(1, 'test', True)]),
              patch.object(wa, 'Tracearr', side_effect=lambda s: mock(s, metadata)),
              patch.object(wa.Settings, 'load', return_value=cfg),
              patch.object(history, 'prepare', fetch), patch.object(history, 'PROMPT_SECONDS', .05)):
            async with wire() as rpc:
                async def request(poll, path, admin=True):
                    result = await rpc('show_watch_statistics', {
                        'query': {'scope': 'server', 'period': {'named': 'lifetime'}},
                        'prepared_only': poll,
                    }, dict(ADMIN, is_admin=admin), path)
                    if result.get('isError'):
                        assert 'structuredContent' not in result
                        return 'expired' if 'expired' in str(result) else 'denied'
                    return result['structuredContent']['version']

                while True:
                    command = await asyncio.to_thread(channel.recv)
                    if command == 'shutdown':
                        break
                    if command == 'pair':
                        status = await asyncio.gather(request(False, '/mcp'), request(False, '/mcp/'))
                    elif command == 'finish':
                        finish.set()
                        await history.cache.pending[1]
                        status = await request(True, '/mcp/')
                    else:
                        status = await request(True, '/mcp', command != 'denied')
                    channel.send((status, starts))
            assert not history.cache.entries and history.cache.pending is None

    asyncio.run(run())


@contextmanager
def worker(cfg):
    context = multiprocessing.get_context('spawn')
    parent, child = context.Pipe()
    process = context.Process(target=_serve, args=(child, cfg))
    process.start()
    child.close()
    def request(command):
        parent.send(command)
        assert parent.poll(30)
        return parent.recv()
    try:
        yield request
    finally:
        if process.is_alive():
            parent.send('shutdown')
        process.join(10)
        parent.close()
        if process.is_alive():
            process.terminate()
            process.join(5)
        assert process.exitcode == 0


def test_worker_affinity_concurrency_and_restart(tmp_path):
    cfg = config(tmp_path)
    with worker(cfg) as primary, worker(cfg) as other:
        assert primary('pair') == (['watch-preparing/1'] * 2, 1)
        assert other('poll') == ('expired', 0)
        assert primary('finish') == ('watch-dashboard/1', 1)
        assert other('poll') == ('expired', 0)
        assert primary('denied') == ('denied', 1)
        assert primary('poll') == ('watch-dashboard/1', 1)
    with worker(cfg) as restarted:
        assert restarted('poll') == ('expired', 0)
        assert restarted('pair') == (['watch-preparing/1'] * 2, 1)
        # Exercise shutdown with a blocked source traversal still in flight.

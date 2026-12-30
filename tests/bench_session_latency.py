"""Latency of repeated MCP scope calls on the connected M454: cold processes, the resident worker (default), and the
worker with the scope held between calls (OPENM454_WORKER_HOLD_S). Reads A0 untriggered at 5 V/div; the generator is
not touched. usage: python tests/bench_session_latency.py [--calls N]"""
import argparse
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))      # this checkout, not an installed copy
from openm454 import mcp_server as M  # noqa: E402

CAPTURE = ['capture', '-c', 'A0', '--vdiv', '5V', '--rate', '10M', '--duration', '1ms', '--trig-mode', 'force', '--no-save',
           '--no-plot']


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--calls', type=int, default=5)
    n = ap.parse_args().calls
    for name, env in (('cold', {'OPENM454_MCP_WORKER': '0'}), ('worker', {}), ('worker, hold 5 s', {'OPENM454_WORKER_HOLD_S': '5'})):
        for k in ('OPENM454_MCP_WORKER', 'OPENM454_WORKER_HOLD_S'):
            os.environ.pop(k, None)
        os.environ.update(env)
        cli = M.Cli()
        took = []
        for _ in range(2 if name == 'cold' else n):
            t = time.perf_counter()
            r = cli.run(CAPTURE, 60.0)
            took.append(time.perf_counter() - t)
            assert r['ok'] and r['acq']['complete'], r
        print('%-17s first %.2f s, then %s s' % (name, took[0], ' '.join('%.2f' % x for x in took[1:])))
        other = subprocess.run([sys.executable, '-m', 'openm454', 'info'], capture_output=True, text=True,
                               cwd=sys.path[0]).stdout
        free = '"ok":true' in other
        print('%-17s another process right after: %s' % ('', 'gets the scope' if free else 'BUSY' if 'BUSY' in other else other[:200]))
        assert free == ('hold' not in name)
        cli.close_worker()


if __name__ == '__main__':
    main()

"""Route B, run from the accepted ace-b4 directory as root."""
import argparse
import csv
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import re
import signal
import socket
from statistics import median
import subprocess as sp
import sys
import time
import traceback
import zipfile
from contextlib import contextmanager

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE if (HERE/'run_latency.py').exists() else HERE.parents[1]/'eval/workloads'))
from run_latency import parse_wrk2

BASE = 'f4d1a6c7a2fc3c14112e964a631f3d3dae0e1807'
SLICES = (1000, 2000, 4000, 8000, 16000)
ACE = Path.cwd()/'build/scx_ace'
WRK = '/usr/local/bin/wrk2'
NGINX = '/usr/sbin/nginx'
SYS = Path('/sys/kernel/sched_ext')
PORT = 18081
CPUS = set(range(16))
OUT = Path.cwd()/'route-b-out'
STOP = []


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def write(name, data):
    (OUT/name).write_text(json.dumps(data, indent=2) + '\n')


def event(**entry):
    with (OUT/'events.jsonl').open('a') as f:
        print(json.dumps(dict(time=time.time(), **entry)), file=f)


def plan():
    return [(us, pair, arm) for us in SLICES for pair in range(1, 7)
            for arm in ('AB' if pair % 2 else 'BA')]


def args(us):
    return [str(ACE), '--slice-us', str(us), '--preempt-us', '0', '--affinity', 'none']


def metrics(raw):
    m = parse_wrk2(raw)
    require(not m['non2xx'] and not m['socket_timeout_count'] and
            not re.search(r'Socket errors:.*\b[1-9]\d*', raw), 'HTTP/socket errors')
    require((m['requests'] or 0) > 0 and re.search(r'\b1\.000000\s+[1-9]\d*\s+inf', raw)
            and re.search(r'\b0\.500000\s+\d+', raw), 'missing histogram or requests')
    require(m['p50_us'] and m['p99_us'] and 0 < m['p50_us'] <= m['p99_us']
            and math.isfinite(m['p99_us']), 'invalid percentiles')
    return m


def report(rows):
    require([(r['slice_us'], r['pair'], r['arm']) for r in rows] == plan(), 'incomplete scan')
    pairs, summary = [], []
    for us in SLICES:
        group = [r for r in rows if r['slice_us'] == us]
        for x, y in zip(group[::2], group[1::2]):
            a, b = sorted((x, y), key=lambda r: r['arm'])
            p = dict(slice_us=us, pair=x['pair'], order=x['arm']+y['arm'])
            for k in ('p99', 'p50'):
                av, bv = a[k+'_us'], b[k+'_us']
                p.update({'A_'+k+'_us': av, 'B_'+k+'_us': bv, k+'_pct': 100*(bv/av-1)})
            pairs.append(p)
        s = dict(slice_us=us, pairs=6)
        for k in ('p99', 'p50'):
            d = [p[k+'_pct'] for p in pairs[-6:]]
            s[k+'_median_pct'] = median(d)
            s[k+'_wins'] = sum(v < 0 for v in d)
        summary.append(s)
    for name, data in [('samples', rows), ('pairs', pairs), ('summary', summary)]:
        with (OUT/(name+'.csv')).open('w', newline='') as f:
            w = csv.DictWriter(f, fieldnames=list(data[0]))
            w.writeheader()
            w.writerows(data)


def state():
    ops = SYS/'root/ops'
    return (SYS/'state').read_text().strip(), ops.read_text().strip() if ops.exists() else ''


def verify(child=None):
    require(not STOP, 'interrupted')
    st, ops = state()
    if child is None:
        require((st, ops) == ('disabled', ''), f'unexpected scheduler {st} {ops}')
    else:
        require(child.poll() is None and st == 'enabled' and ops in ('ace', 'scx_ace'),
                f'ACE lost {st} {ops}')
        require(Path(f'/proc/{child.pid}/cmdline').read_bytes().split(b'\0')[:-1] ==
                list(map(os.fsencode, child.args)), 'ACE cmdline changed')


def wait_for(predicate, msg):
    end = time.monotonic()+6
    while not predicate():
        require(time.monotonic() < end and not STOP, msg)
        time.sleep(.05)


@contextmanager
def owned(cmd, label):
    with (OUT/(label+'.log')).open('w') as log:
        proc = sp.Popen(cmd, stdout=log, stderr=sp.STDOUT)
        try:
            event(start=cmd, pid=proc.pid)
            yield proc
        finally:
            early = proc.poll() is not None
            if not early:
                proc.terminate()
            forced = False
            try:
                rc = proc.wait(5)
            except sp.TimeoutExpired:
                forced = True
                proc.kill()
                rc = proc.wait(5)
            event(stop=label, pid=proc.pid, rc=rc, early=early, forced=forced)
            require(not early and rc == 0 and not forced, 'abnormal stop '+label)


def ping():
    c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=2)
    try:
        c.request('GET', '/')
        r = c.getresponse()
        require(r.status == 200 and r.read() == b'ace-route-b', 'wrong HTTP endpoint')
        return True
    except ConnectionRefusedError:
        return False
    finally:
        c.close()


def measure(i, server, child, durations=(10, 60)):
    require(ping(), 'nginx unavailable')
    for seconds in durations:
        cmd = ['taskset', '-c', '0-15', WRK, '-t', '8', '-c', '64', '-R', '2500',
               '-d', str(seconds)+'s', '--latency', f'http://127.0.0.1:{PORT}/']
        path = OUT/f'{i:02d}-{seconds}s'
        start = time.monotonic()
        with path.with_suffix('.stdout').open('w') as out, path.with_suffix('.stderr').open('w') as err:
            with sp.Popen(cmd, stdout=out, stderr=err) as p:
                try:
                    event(command=cmd, pid=p.pid, trial=i, scheduler=state())
                    while p.poll() is None:
                        verify(child)
                        require(server.poll() is None and os.sched_getaffinity(server.pid) == CPUS,
                                'nginx lost or affinity drift')
                        if time.monotonic()-start > 0.5 and p.poll() is None:
                            require(os.sched_getaffinity(p.pid) == CPUS, 'wrk2 affinity drift')
                        require(time.monotonic()-start < seconds+15, 'wrk2 timeout')
                        time.sleep(.25)
                finally:
                    if p.poll() is None:
                        p.kill()
                    p.wait()
        verify(child)
        elapsed = time.monotonic()-start
        event(trial=i, elapsed=elapsed, rc=p.returncode, scheduler=state())
        require(p.returncode == 0 and elapsed >= seconds-.5, 'wrk2 failed or short run')
        raw = path.with_suffix('.stdout').read_text() + '\n' + path.with_suffix('.stderr').read_text()
        require(not re.search(r'(Socket errors:|Non-2xx or 3xx responses:).*\b[1-9]\d*', raw),
                'HTTP errors')
    parsed = metrics(raw)
    require(abs(parsed['requests']/(seconds*2500)-1) <= .05, 'rate deviation >5%')
    return parsed


def scan(server):
    rows = []
    for i, (us, pair, arm) in enumerate(plan(), 1):
        print(f'{i}/60 slice_us={us} pair={pair} arm={arm}', flush=True)
        verify()
        if arm == 'B':
            with owned(args(us), f'ace-{i:02d}') as child:
                wait_for(lambda: child.poll() is not None or state()[0] == 'enabled', 'attach timeout')
                verify(child)
                m = measure(i, server, child)
            wait_for(lambda: state() == ('disabled', ''), 'detach timeout')
        else:
            m = measure(i, server, None)
        verify()
        row = dict(trial=i, slice_us=us, pair=pair, arm=arm, formal=False, **m)
        event(sample=row)
        rows.append(row)
    return rows


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def snapshot():
    units = ['ace-observer', 'irqbalance', 'tuned', 'nginx', 'redis-server']
    services = sp.run(['systemctl', 'is-active', *units], capture_output=True,
                      text=True, timeout=10).stdout.splitlines()
    procs = []
    for path in Path('/proc').glob('[0-9]*/comm'):
        try:
            name = path.read_text().strip()
        except ProcessLookupError:
            continue
        except FileNotFoundError:
            continue
        if name in ('nginx', 'wrk2', 'scx_ace'):
            procs.append([path.parent.name, name])
    return dict(services=services, scheduler=state(), processes=procs,
                online=Path('/sys/devices/system/cpu/online').read_text().strip(),
                turbo=Path('/sys/devices/system/cpu/intel_pstate/no_turbo').read_text().strip(),
                thp=Path('/sys/kernel/mm/transparent_hugepage/enabled').read_text().strip())


def preflight(before):
    osname = platform.freedesktop_os_release()['PRETTY_NAME']
    require(all(x in osname for x in ('openEuler', '24.03', 'SP3')) and
            platform.machine() == 'x86_64' and platform.release() == '6.12.119'
            and 'i9-14900HX' in Path('/proc/cpuinfo').read_text(), 'host mismatch')
    require(sys.version_info[:3] == (3, 11, 6) and before['online'] == '0-31'
            and os.sched_getaffinity(0) == set(range(32)) and
            Path('/sys/fs/cgroup/cgroup.controllers').exists() and
            os.access('/sys/kernel/btf/vmlinux', os.R_OK), 'R5 prerequisites')
    verify()
    require(before['services'] == ['active']*3+['inactive']*2 and not before['processes']
            and before['turbo'] == '0' and '[always]' in before['thp'], 'R5 drift, see before.json')
    require(json.loads(Path('evidence/result.json').read_text()) ==
            {'status': 'PASS', 'step': 'complete'}, 'B4 PASS required')
    require(Path('pre-run.txt').read_bytes() == Path('after.txt').read_bytes() ==
            Path('build/before.txt').read_bytes(), 'B4 snapshot mismatch')
    require(Path('build/SHA256SUMS').read_bytes() == Path('evidence/SHA256SUMS').read_bytes()
            == sp.check_output(['sha256sum', 'scx_ace', 'manifest.txt'], cwd='build')
            and 'project_commit='+BASE in Path('build/manifest.txt').read_text().splitlines(),
            'wrong B4 build')
    for exe in (NGINX, WRK, str(ACE)):
        require(os.access(exe, os.X_OK), exe)
        libs = sp.run(['ldd', exe], capture_output=True, text=True, timeout=10)
        event(exe=exe, sha256=sha(exe), libraries=libs.stdout+libs.stderr)
        require('not found' not in libs.stdout+libs.stderr, 'missing library '+exe)
    sp.run([str(ACE), '--help'], check=True)
    require('nginx/1.24.0' in sp.check_output([NGINX, '-v'], stderr=sp.STDOUT, text=True), 'nginx version')
    sp.run(['taskset', '-c', '0-15', '/usr/bin/python3', '-IBS', '-c',
            'import os; assert os.sched_getaffinity(0)==set(range(16))'], check=True)
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('127.0.0.1', PORT))
    conf = OUT/'nginx.conf'
    conf.write_text(f"""daemon off;
master_process off;
pid {OUT}/nginx.pid;
error_log stderr warn;
events {{ worker_connections 1024; }}
http {{
  access_log off;
  server {{ listen 127.0.0.1:{PORT}; location / {{ return 200 "ace-route-b"; }} }}
}}
""")
    server = [NGINX, '-p', str(OUT)+'/', '-c', str(conf)]
    sp.run(server+['-t'], check=True)
    write('plan.json', dict(formal=False, base=BASE, host=osname, python=sys.version,
                            runner=sha(__file__), trials=plan(), flags=[args(u) for u in SLICES]))
    return ['taskset', '-c', '0-15', *server]


def main():
    global OUT
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    for key in ('plan', 'check', 'run'):
        mode.add_argument('--'+key, action='store_true')
    opt = parser.parse_args()
    if opt.plan:
        print(json.dumps(dict(formal=False, trials=plan(), commands=[args(u) for u in SLICES])))
        return
    require(sys.platform == 'linux' and os.geteuid() == 0, 'Linux root required')
    import fcntl
    os.environ.update(PATH='/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C')
    os.umask(0o077)
    lock = open('/run/ace-r5-reap.lock', 'a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if opt.check:
        OUT = OUT.with_name('route-b-check-'+str(time.time_ns()))
    else:
        require(os.getenv('ACE_ENABLE_REAL_SCX') == '1', 'explicit SCX opt-in required')
    require(not OUT.with_suffix('.zip').exists(), 'existing evidence archive')
    OUT.mkdir()
    print('OUTPUT', OUT, flush=True)
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda s, frame: STOP.append(s))
    result = dict(status='BLOCKED', formal=False)
    try:
        before = snapshot()
        write('before.json', before)
        server = preflight(before)
        kernel_before = sp.check_output(['dmesg'], timeout=10).splitlines()
        (OUT/'kernel-before.log').write_bytes(b'\n'.join(kernel_before[-8:])+b'\n')
        try:
            with owned(server, 'nginx') as proc:
                wait_for(ping, 'nginx startup')
                if opt.run:
                    rows = scan(proc)
                else:
                    write("smoke.json", measure(0, proc, None, (20,)))
        finally:
            after = snapshot()
            write('after.json', after)
            log = sp.check_output(['dmesg'], timeout=10).splitlines()
            start = len(kernel_before)
            if log[:start] != kernel_before:
                start = 0
            changes = b'\n'.join(line for line in log[start:] if re.search(
                rb'sched_ext|scx_ace|runnable task stall|failed to run for', line, re.I))
            (OUT/'kernel-scx.log').write_bytes(changes)
            require(before == after, 'restore failed, see after.json')
            require(not re.search(rb'runnable task stall|failed to run for', changes, re.I),
                    'kernel stall or log rotation with ambiguous stall')
        verify()
        if opt.run:
            report(rows)
            result.update(status='PASS', trials=60, pairs=30)
        else:
            result.update(status='CHECK_OK')
    except BaseException:
        result.update(reason=traceback.format_exc())
        raise
    finally:
        write('result.json', result)
        files = sorted(OUT.iterdir())
        (OUT/'SHA256SUMS').write_text(''.join(f'{sha(f)}  {f.name}\n' for f in files if f.is_file()))
        with zipfile.ZipFile(OUT.with_suffix('.zip'), 'x', zipfile.ZIP_DEFLATED) as archive:
            for f in OUT.iterdir():
                if f.is_file():
                    archive.write(f, f.name)
        print(result, OUT.with_suffix('.zip'))


if __name__ == '__main__':
    main()

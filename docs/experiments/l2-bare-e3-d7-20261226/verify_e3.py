"""E3 replay v1.0; offline only. Extracts pinned evidence into a temporary directory."""
from pathlib import Path
import sys,json,hashlib,csv,statistics,re,zipfile,tempfile
from collections import Counter
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def load(path): return json.loads(path.read_bytes())
def digest(path): return hashlib.sha256(path.read_bytes()).hexdigest()
SLICES = (1000, 2000, 4000, 8000, 16000)
PLAN = [(us, n, arm) for us in SLICES for n in range(1, 7) for arm in ('AB' if n % 2 else 'BA')]
def manifest(folder, expected=None):
    rows = (folder / 'SHA256SUMS').read_text().splitlines()
    need(rows, 'empty manifest ' + str(folder))
    listed = {}
    for row in rows:
        need('  ' in row, 'malformed manifest row')
        sha, name = row.split('  ', 1)
        rel = Path(name)
        target = folder / name
        need(re.fullmatch('[0-9a-f]{64}', sha) is not None and name not in listed
             and not rel.is_absolute() and '..' not in rel.parts
             and target.resolve().is_relative_to(folder.resolve())
             and target.is_file() and not target.is_symlink(), 'unsafe manifest ' + name)
        listed[name] = sha
        need(digest(target) == sha, 'checksum ' + name)
    if expected is not None:
        need(set(listed) == set(expected), 'manifest entries mismatch')
        for name, sha in expected.items():
            need(listed[name] == sha, 'pinned digest ' + name)
    return listed


def complete_manifest(folder):
    listed = manifest(folder)
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()}
    need(actual == set(listed) | {'SHA256SUMS'}, 'manifest coverage mismatch ' + str(folder))
    return listed


def audit(folder, scan):
    result = load(folder / 'result.json')
    need(result['formal'] is False and result['status'] == ('PASS' if scan else 'CHECK_OK'),
         str(result))
    need(load(folder / 'before.json') == load(folder / 'after.json'), 'route restore')
    complete_manifest(folder)
    with zipfile.ZipFile(folder.with_suffix('.zip')) as z:
        files = {p.name for p in folder.iterdir() if p.is_file()}
        need(z.testzip() is None and len(z.namelist()) == len(files) and set(z.namelist()) == files
             and all(z.read(k) == (folder / k).read_bytes() for k in files), 'route zip mismatch')
    events = [json.loads(line) for line in (folder / 'events.jsonl').read_text().splitlines()]
    stops = [e for e in events if 'stop' in e]
    need(len(stops) == (31 if scan else 1) and all(not e['early'] and not e['forced']
         and e['rc'] == 0 for e in stops), 'abnormal stop')
    need(not re.search('runnable task stall|failed to run for',
                       (folder / 'kernel-scx.log').read_text(errors='replace'), re.I), 'stall')
    if scan:
        # route_b logs the nginx start as a "start" event too; keep only ACE loads.
        starts = [e for e in events if 'start' in e
                  and isinstance(e['start'], list) and e['start']
                  and Path(e['start'][0]).name == 'scx_ace']
        b_slices = [us for us, n, arm in PLAN if arm == 'B']
        need(len(starts) == 30, 'ACE start count')
        for e, us in zip(starts, b_slices):
            cmd = e['start']
            need(len(cmd) == 7 and cmd[1:] == ['--slice-us', str(us), '--preempt-us', '0',
                                              '--affinity', 'none'], 'ACE start flags mismatch')
    cmds = [e for e in events if 'command' in e]
    need(len(cmds) == (120 if scan else 1), 'HTTP command count')
    for e in cmds:
        cmd = e['command']
        need(isinstance(cmd, list) and cmd[:4] == ['taskset', '-c', '0-15', '/usr/local/bin/wrk2']
             and cmd[4:6] == ['-t', '8'] and cmd[6:8] == ['-c', '64'] and cmd[8:10] == ['-R', '2500']
             and cmd[10] == '-d' and cmd[11] in ('10s', '60s', '20s')
             and cmd[12:] == ['--latency', 'http://127.0.0.1:18081/'], 'HTTP flags mismatch')
    if scan:
        durations = [e['command'][11] for e in cmds]
        need(durations.count('10s') == 60 and durations.count('60s') == 60, 'HTTP duration count')
    else:
        need([e['command'][11] for e in cmds] == ['20s'], 'HTTP duration count')
    if scan:
        for i in range(1, 61):
            for sec in (10, 60):
                for ext in ('stdout', 'stderr'):
                    p = folder / f'{i:02d}-{sec}s.{ext}'
                    need(p.is_file() and not p.is_symlink(), 'missing raw HTTP ' + p.name)
    else:
        for ext in ('stdout', 'stderr'):
            p = folder / f'00-20s.{ext}'
            need(p.is_file() and not p.is_symlink(), 'missing raw HTTP ' + p.name)
    if not scan:
        return
    need(result['trials'] == 60 and result['pairs'] == 30, 'incomplete')

    def read(name):
        with (folder / (name + '.csv')).open(newline='') as f:
            return list(csv.DictReader(f))

    rows, pairs, summary = map(read, ('samples', 'pairs', 'summary'))
    need((len(rows), len(pairs), len(summary)) == (60, 30, 5), 'csv counts')
    samples = [e['sample'] for e in events if 'sample' in e]
    need(len(samples) == 60, 'missing sample')
    for i, (row, sample, key) in enumerate(zip(rows, samples, PLAN), 1):
        need((int(row['slice_us']), int(row['pair']), row['arm']) == key and int(row['trial']) == i
             and sample['formal'] is False and all(row[k] == str(sample[k]) for k in
             ('trial', 'slice_us', 'pair', 'arm', 'p99_us', 'p50_us', 'requests'))
             and 0 < float(row['p50_us']) <= float(row['p99_us']) < float('inf')
             and abs(int(row['requests']) / 150000 - 1) <= .05, 'sample ' + str(i))
    for j, us in enumerate(SLICES):
        s = summary[j]
        need(int(s['slice_us']) == us and int(s['pairs']) == 6, 'summary group')
        for k in ('p99', 'p50'):
            diffs = []
            for i in range(j * 6, j * 6 + 6):
                x, y = rows[2 * i:2 * i + 2]
                a, b = sorted((x, y), key=lambda r: r['arm'])
                d = 100 * (float(b[k + '_us']) / float(a[k + '_us']) - 1)
                pair = pairs[i]
                need(int(pair['slice_us']) == us and int(pair['pair']) == i % 6 + 1 and
                     pair['order'] == x['arm'] + y['arm'] and abs(float(pair[k + '_pct']) - d) < 1e-7,
                     'pair mismatch')
                diffs.append(d)
            need(abs(float(s[k + '_median_pct']) - statistics.median(diffs)) < 1e-7
                 and int(s[k + '_wins']) == sum(d < 0 for d in diffs), 'summary mismatch')



p=Path(sys.argv[1])
need(digest(p)=='1ad5973476c8e85b7cd3ecb4898a704fed99868f8c752c9beeccd1b67ef4d411'.replace(' ',''),'wrong input')
with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(p) as z:
    root=Path(tmp)
    hashes=json.loads(z.read('hashes.json'))
    need(len(z.namelist())==len(hashes)+1 and set(z.namelist())==set(hashes)|{'hashes.json'} and not z.testzip(),'coverage/CRC')
    z.extractall(root)
    need(all(digest(root/f)==h for f,h in hashes.items()),'hash mismatch')
    print('Evidence',digest(p),'hashed files',len(hashes))
    print('Original outer result UNCHANGED:',load(root/'result.json'))
    print('Revision',load(root/'version.json')['route'])
    w=root/'ace-b4'
    print('B4',load(w/'evidence/result.json'))
    folder=w/'route-b-out'
    print('Runner',load(folder/'plan.json')['runner'])
    events=[json.loads(x) for x in (folder/'events.jsonl').read_bytes().splitlines()]
    starts=[e['start'] for e in events if 'start' in e]
    print('Starts',len(starts),Counter(Path(cmd[0]).name for cmd in starts))
    need(sum('/usr/sbin/nginx' in cmd for cmd in starts)==1,'nginx')
    check,=[f for f in w.glob('route-b-check-*') if f.is_dir()]
    audit(check,False)
    audit(folder,True)
    print('Smoke and scan PASS',load(folder/'result.json'))
    print((folder/'summary.csv').read_text())

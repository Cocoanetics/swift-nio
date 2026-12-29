"""Run each case in an independent process, keeping evidence even after a crash."""
import json, os, re, shutil, stat, subprocess, sys, time
from pathlib import Path

root = Path.cwd()
nio = root / 'swift-nio'
logs = root / 'results'
logs.mkdir(exist_ok=True)
kind, variant, sha = sys.argv[1:]
def git(path, *args):
    return subprocess.check_output(['git', '-C', path, *args], text=True).strip()

assert git(nio,'rev-parse','HEAD') == sha
print('SwiftNIO tree', sha, variant, os.environ.get('ImageVersion'), flush=True)
if kind == 'churn':
    os.chdir('mcp')
    assert git('.', 'rev-parse','HEAD') == '2a3c53405d38c0184cc52c96878c308db61f9fcb'
    test = Path('Tests/SwiftMCPTests/HTTPTransportLifecycleTests.swift')
    src = test.read_text(encoding='utf-8')
    begin = src.index('        .disabled(\n            if: Self.selectorPollsClosedSockets,')
    end = src.index('        .loopbackExclusive', begin)
    test.write_text(src[:begin]+src[end:],encoding='utf-8')
    print(git('.', 'diff', '--', test))
    shutil.copyfile(root/'validation/mcp-lock.json', 'Package.resolved')
    subprocess.run(['swift','package','--force-resolved-versions','resolve'],check=True)
    dep = Path('.build/checkouts/swift-nio')
    assert git(dep,'rev-parse','HEAD') == 'ba59188d8fe2b3ae302e70d8836c62a0d50fc38d'
    # Overlay only the two selector files in this disposable checkout before compilation.
    for name in ['SelectorGeneric.swift','SelectorWSAPoll.swift']:
        rel = Path('Sources/NIOPosix')/name
        (dep/rel).chmod(stat.S_IREAD|stat.S_IWRITE)
        shutil.copyfile(nio/rel,dep/rel)
    def verify():
        for path in (nio/'Sources').rglob('*'):
            if path.is_file():
                dest = dep/path.relative_to(nio)
                if dest.read_bytes().replace(b'\r\n',b'\n') != path.read_bytes().replace(b'\r\n',b'\n'):
                    raise RuntimeError(f'Source mismatch {dest}')
    verify()
    print(git(dep, 'diff','--stat'))
    opts = ['--build-system','swiftbuild','--force-resolved-versions']
    subprocess.run(['swift','build',*opts,'--build-tests'],check=True)
    verify()
    count, pattern = 100, 'stopUnderConnectionChurn'
else:
    os.chdir(nio)
    opts = ['--build-system','swiftbuild']
    subprocess.run(['swift','build',*opts,'--build-tests'],check=True)
    count, pattern = 1, 'testReplacementChannelReadsAfterCloseAndConnectOnSameTick'

results = []
for i in range(1,count+1):
    start = time.monotonic()
    path = logs / f'{i:03}.txt'
    with path.open('wb') as out:
        p = subprocess.Popen(['swift','test',*opts,'--skip-build','--filter',pattern],
                             stdout=out,stderr=subprocess.STDOUT)
        try:
            rc = p.wait(timeout=230)
        except subprocess.TimeoutExpired:
            subprocess.run(['taskkill','/T','/F','/PID',str(p.pid)])
            rc = 'timeout'
    text = path.read_text(errors='replace',encoding='utf-8')
    if kind == 'churn':
        ok = 'under connection churn' in text and re.search(r'Test run with 1 test .*passed',text)
    else:
        ok = pattern in text and re.search(r'Executed 1 test, with 0 failures',text)
    status = ('pass' if rc==0 and ok else 'timeout' if rc=='timeout' else
              'event-loop-assertion' if 'runningAndAcceptingNewRegistrations' in text else
              'unverified' if rc==0 else 'other-failure')
    row = dict(index=i,status=status,exit=rc,elapsed=round(time.monotonic()-start,2))
    print(row,flush=True)
    if i==1 or status!='pass':
        print(text[-2400:].encode('ascii','replace').decode(),flush=True)
    results.append(row)
    (logs/'summary.json').write_text(json.dumps(dict(sha=sha,variant=variant,kind=kind,results=results),indent=2))
    if status=='unverified' or (i>=3 and all(x['status']=='other-failure' for x in results) and pattern not in text and 'under connection churn' not in text):
        raise SystemExit('Check test selection or runner before counting attempts')
if kind=='churn':
    verify()
print('TOTAL',len(results),'PASSED',sum(r['status']=='pass' for r in results))
sys.exit(int(any(r['status']!='pass' for r in results)))

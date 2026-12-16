"""Audit the reviewed Git allowlist and optionally export a clean, uncommitted copy."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
TEXT = {'.js','.css','.html','.cmd','.py','.ps1','.md','.txt','.json','.jsonl','.csv','.toml','.yaml','.yml','.example','.gitignore'}
PATTERNS = {
    'api_key_shape': re.compile(r'(?<![A-Za-z0-9])sk-[A-Za-z0-9_.-]{24,}'),
    'github_token_shape': re.compile(r'(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})'),
    'private_key': re.compile(r'-----BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----'),
    'aws_access_key': re.compile(r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b'),
}
ASSIGNMENT = re.compile(r'''(?i)(?<![A-Za-z0-9_])([A-Za-z_]*(?:api[_-]?key|password|passwd|access_token|secret))["']?\s*[:=]\s*["']([^"'\r\n]{4,})["']''')


def git(*args, cwd=ROOT):
    result=subprocess.run(['git',*args],cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    if result.returncode:
        # No credential commands are run here; keep native errors out of public reports.
        raise RuntimeError('Local Git inventory command failed (exit %s); no export performed.' % result.returncode)
    return result.stdout


def candidates(root=ROOT):
    """Use Git's own ignore semantics without initializing or staging the project."""
    with tempfile.TemporaryDirectory(prefix='hk-git-list-') as temporary:
        temporary=str(Path(temporary).resolve())  # Normalize Windows 8.3 TEMP paths.
        git('init','-q',temporary)
        data = git('--git-dir='+str(Path(temporary)/'.git'), '--work-tree='+str(root),
                   'ls-files','--others','--exclude-standard','-z',cwd=root)
    return sorted(p.decode('utf-8') for p in data.split(b'\0') if p)


def findings(data, label):
    try:
        text = data.decode('utf-8-sig')
    except UnicodeError:
        return []
    found = []
    for index,line in enumerate(text.splitlines(),1):
        kinds = [name for name,pattern in PATTERNS.items() if pattern.search(line)]
        for name,value in ASSIGNMENT.findall(line):
            if name.upper() == 'MISSING_API_KEY':  # Known error-code -> human message mapping.
                continue
            # Only obvious unit-test/template placeholders are exempted.
            if not value.lower().startswith(('unit-test-','test-','mock-','offline-','your_','example-')):
                kinds.append('credential_literal_review_required')
        found.extend({'path':label,'line':index,'kind':kind} for kind in set(kinds))
    return found  # Never include the matched value or line contents.


def scan_file(path, label):
    found = []
    if path.suffix.lower() == '.zip':
        with zipfile.ZipFile(path) as archive:
            if sum(x.file_size for x in archive.infolist()) > 50*1024*1024:
                return [{'path':label,'kind':'oversized_archive'}]
            for entry in archive.infolist():
                if Path(entry.filename).suffix.lower() in TEXT:
                    found += findings(archive.read(entry),label+'!'+entry.filename)
    elif path.suffix.lower() in TEXT or path.name in ('.gitignore','.env.example'):
        found += findings(path.read_bytes(),label)
    return found


def history_audit(root, selected):
    if not (root/'.git').exists():
        return {'repository_exists':False,'commits':0,'blobs_scanned':0,'findings':[],
                'note':'No local Git history; this does not audit any external repository.'}
    tracked = {s.decode('utf-8') for s in git('ls-files','-z',cwd=root).split(b'\0') if s}
    extra = sorted(tracked-set(selected))
    found = [{'path':p,'kind':'tracked_outside_publication_allowlist'} for p in extra]
    commits = git('rev-list','--all',cwd=root).splitlines()
    objects = git('rev-list','--objects','--all',cwd=root).decode('utf-8').splitlines()
    count = 0
    for item in objects:
        oid,_,label = item.partition(' ')
        if git('cat-file','-t',oid,cwd=root).strip() != b'blob':
            continue
        count += 1
        if int(git('cat-file','-s',oid,cwd=root)) <= 10*1024*1024:
            found += findings(git('cat-file','blob',oid,cwd=root),'history:'+label+'@'+oid[:12])
    for commit in commits:
        oid=commit.decode('ascii')
        found += findings(git('show','-s','--format=%B',oid,cwd=root),'commit-message:'+oid[:12])
    return {'repository_exists':True,'commits':len(commits),'blobs_scanned':count,'findings':found}


def audit(root=ROOT):
    files = candidates(root)
    rows, issues = [], []
    for name in files:
        path=root/name
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            issues.append({'path':name,'kind':'path_outside_checkout'});continue
        if path.stat().st_size > 10*1024*1024:
            issues.append({'path':name,'kind':'oversized_file'});continue
        if path.name == '.env' or path.name.endswith('.password') or '.venv' in path.parts:
            issues.append({'path':name,'kind':'credential_or_environment_file'});continue
        issues += scan_file(path,name)
        rows.append({'path':name,'bytes':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
    history=history_audit(root,files)
    issues += history['findings']
    return {'status':'PASS' if not issues else 'BLOCKED','file_count':len(files),
            'bytes':sum(r['bytes'] for r in rows),'files':rows,'findings':issues,'history':history,
            'scope':'Heuristic scan plus reviewed allowlist; no network, commits, staging or pushes.'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,help='New, nonexistent directory for a clean export')
    parser.add_argument('--manifest',type=Path,help='Local audit record (kept outside the publication allowlist)')
    args=parser.parse_args()
    report=audit()
    if args.manifest:
        args.manifest.parent.mkdir(parents=True,exist_ok=True)
        args.manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    if report['findings']:
        print(json.dumps({'status':'BLOCKED','findings':report['findings']},ensure_ascii=False))
        return 1
    if args.output:
        output=args.output.resolve()
        if output.exists() or ROOT.is_relative_to(output):
            raise SystemExit('Export must be a new directory, not the project or an ancestor.')
        output.mkdir(parents=True)
        for entry in report['files']:
            target=output/entry['path'];target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(ROOT/entry['path'],target)
            if hashlib.sha256(target.read_bytes()).hexdigest()!=entry['sha256']:
                raise SystemExit('Export hash mismatch: '+entry['path'])
    print(json.dumps({k:report[k] for k in ('status','file_count','bytes','history')},ensure_ascii=False))
    return 0


if __name__=='__main__':
    raise SystemExit(main())

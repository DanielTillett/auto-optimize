#!/usr/bin/env python3
"""Exercise the exploratory commands against disposable plain and repository searches."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[2] / 'skills' / 'auto-optimize-code' / 'scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / 'dashboard'))

import autoopt
import experiments
import monitor_writer
import run_iteration
import scan
import scout
import tradeoffs


BENCH = """import json, os, sys
from pathlib import Path
seed, out, src = sys.argv[1:]
repeat = int(os.environ.get('AUTOOPT_INNER_REPEATS', '1'))
value = float((Path(src) / 'speed').read_text())
info = {'objective': value, 'gates': {'errors': 0}, 'inner_repeats': repeat,
    'observers': {'peak': 15 if value == 10 else 8.6}}
(Path(out) / 'metrics.json').write_text(json.dumps(info))
"""
COMPARE = """import os, sys
from pathlib import Path
src, ref = map(Path, sys.argv[1:])
if os.environ.get('AUTOOPT_WRITE_REFERENCE'):
    (ref / 'original').write_text((src / 'speed').read_text())
sys.exit(0 if (ref / 'original').read_text() == '10' else 1)
"""


def call(*args, ok=True, runner=False):
	script = SCRIPTS / ('run_iteration.py' if runner else 'autoopt.py')
	proc = subprocess.run([sys.executable, script, *args], text=True,
		capture_output=True, timeout=100)
	if ok != (proc.returncode == 0):
		raise AssertionError('{}\n{}{}'.format(args, proc.stdout, proc.stderr))
	return proc.stdout if ok else proc.stderr


class Features(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.base = Path(tmp.name).resolve()
		self.work = self.base / 'old search'
		self.root = self.work / 'autooptimize'

	def fixture(self, repo=False):
		src = self.base / 'source'
		src.mkdir()
		(src / 'speed').write_text('10')
		(src / 'extra').write_text('original')
		bench = self.base / 'bench.py'
		bench.write_text(BENCH)
		args = ['--copy', bench]
		if repo:
			autoopt.git('init', '-q', str(src))
			autoopt.git('-C', str(src), 'add', '.')
			autoopt.git('-C', str(src), '-c', 'user.name=Test', '-c',
				'user.email=test@localhost', 'commit', '-qm', 'fixture')
			args.extend(['--repo', src, '--tests', 'test -f speed'])
			bench = shlex.quote(str(self.root / 'harness' / bench.name))
		else:
			args.extend(['--copy', src / 'speed', '--copy', src / 'extra'])
			bench = bench.name
		call('init', self.work, '--task', 'test', '--no-gpu', '--runs', '3',
			'--objective', 'time', '--direction', 'min', '--unit', 'ms',
			'--gates', '[{"name":"errors","threshold":0,"op":"=="}]',
			'--observers', 'peak', '--command', '{} {} {{seed}} {{out}} {{src}}'
			.format(shlex.quote(sys.executable), bench), *args)
		(self.root / 'spec.md').write_text('# Test search\n')
		(self.root / 'checks').mkdir()
		probe = self.root / 'checks' / 'compare.py'
		probe.write_text(COMPARE)
		config = autoopt.load_config(self.root)
		config['checks'] = {'compare': shlex.join([sys.executable, str(probe)])
			+ ' {src} {reference}', 'time': 'cat {src}/speed'}
		autoopt.write_json(self.root / 'config.json', config)
		autoopt.record_harness(str(self.root))
		call(self.root / 'iterations' / '0', runner=True)
		for i, (file, value) in enumerate([('speed', '2'), ('extra', 'redundant')], 1):
			call('new', self.work, '--id', str(i), '--parent', str(i - 1),
				'--title', 'trial', '--category', 'MICRO')
			directory = self.root / 'iterations' / str(i)
			((directory / 'src' if repo else directory) / file).write_text(value)
			call(directory, runner=True)
		return config

	def test_tradeoffs(self):
		self.fixture()
		path = self.root / 'iterations' / '2' / 'result.json'
		record = json.loads(path.read_text())
		record['runs'][1]['observers']['peak'] = None
		autoopt.write_json(path, record)
		before = path.read_bytes()
		args = ['tradeoffs', self.work, '--id', 'A1', '--max', 'peak=10', '--json']
		rows = {row['id']: row for row in json.loads(call(*args))['rows']}
		self.assertEqual(rows['A1']['outcome'], 'shortlist')
		self.assertEqual(rows['A2']['outcome'], 'retest')
		self.assertEqual(rows['A0']['outcome'], 'exclude')
		self.assertEqual(before, path.read_bytes())
		record['runs'][0]['observers']['peak'] = 11
		autoopt.write_json(path, record)
		self.assertIn('peak max 11', call(*args))
		self.assertIn('observer', call(*args, '--min', 'oops=1', ok=False))
		self.assertIn('finite', call(*args, '--within-pct', 'nan', ok=False))

	def test_screen_and_subset(self):
		cfg = {'observers': [], 'gates': [], 'runs_per_iteration': 3,
			'tests': {'command': 'pytest'}}
		row = {'status': 'ok', 'stage': 'screen', 'tests': {'pass': True,
			'scope': 'subset'}, 'objective': {'median': 12}}
		missing = tradeoffs.evidence(cfg, row)['retest']
		self.assertIn('full tests required', missing)
		self.assertIn('screen only', missing)
		self.assertIsNone(tradeoffs.evidence(cfg, dict(row, control=True)))
		row['tests'].update(scope='full', settings={'command': 'old'})
		self.assertIn('full tests required', tradeoffs.evidence(cfg, row)['retest'])

	def test_scout(self):
		folder = self.base / 'project'
		folder.mkdir()
		script = folder / 'sample.py'
		script.write_text("def work():\n    open('scratch', 'w').close()\n"
			"    return sum(i*i for i in range(20000))\nprint(work())\n")
		args = ['scout', '--repo', folder, '--runs', '2', '--json']
		data = json.loads(call(*args, '--', 'python3', 'sample.py'))
		self.assertEqual(data['stdout'], 'stable')
		self.assertFalse((folder / 'scratch').exists())
		self.assertIn('sample.py', [row['file'] for row in data['hotspots']])
		script.write_text('import os\nprint(os.getpid())\n')
		self.assertEqual(json.loads(call(*args, '--', 'sample.py'))['advice'],
			'check benchmark')
		script.write_text('import time\ntime.sleep(3)\n')
		self.assertIn('timed out', call(*args, '--timeout', '0.1', '--',
			'sample.py', ok=False))

	def test_scout_imports_and_workers(self):
		src = self.work / 'src'
		src.mkdir(parents=True)
		(src / 'worklib.py').write_text("def spin():\n    return sum(i*i for i in range(100000))\n")
		script = self.work / 'sample.py'
		script.write_text("from pathlib import Path\nimport worklib\n"
			"assert Path(worklib.__file__).parent == Path.cwd() / 'src'\nprint(worklib.spin())\n")
		args = ['scout', '--repo', self.work, '--runs', '2', '--json', '--', 'sample.py']
		# Exercise both a source PYTHONPATH and an editable install via a .pth file.
		venv = self.base / 'env'
		subprocess.run([sys.executable, '-m', 'venv', '--without-pip', venv], check=True)
		python = venv / 'bin/python'
		library = subprocess.check_output([python, '-c',
			'import site; print(site.getsitepackages()[0])'], text=True).strip()
		(Path(library) / 'editable.pth').write_text(str(src) + '\n')
		for path in ['', str(src)]:
			data = json.loads(subprocess.check_output([python, SCRIPTS / 'autoopt.py', *args],
				env=dict(os.environ, PYTHONPATH=path), text=True, timeout=30))
			self.assertEqual(data['imports_from_source'], [])
			self.assertIn('src/worklib.py', [row['file'] for row in data['hotspots']])
			self.assertGreater(data['startup_seconds'], 0)
			self.assertEqual(data['estimated_workload_seconds'],
				max(0, data['median_seconds'] - data['startup_seconds']))
		# A nested script should not see a same-named file in the project root.
		(self.work / 'bench').mkdir()
		(self.work / 'lib').mkdir()
		(self.work / 'lib/helper.py').write_text("value = 123\n")
		(self.work / 'worklib.py').write_text("raise RuntimeError('wrong import')\n")
		(self.work / 'bench/run.py').write_text(script.read_text()
			+ 'import helper\nassert helper.value == 123\n')
		for cwd in [self.base, self.work]:
			data = json.loads(subprocess.check_output(
				[python, SCRIPTS / 'autoopt.py', *args[:-1], 'bench/run.py'],
				env=dict(os.environ, PYTHONPATH='lib' + os.pathsep + str(src)),
				cwd=cwd, text=True, timeout=30))
			self.assertEqual(data['imports_from_source'], [])
			self.assertIn('src/worklib.py', [row['file'] for row in data['hotspots']])
		(self.work / 'link').symlink_to(src, target_is_directory=True)
		self.assertIn('symlinks', call(*args[:-1], 'link/worklib.py', ok=False))
		pidfile = self.base / 'worker'
		script.write_text("import subprocess, sys\nfrom pathlib import Path\n"
			"worker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'])\n"
			"Path(sys.argv[1]).write_text(str(worker.pid))\n")
		self.assertIn('unfinished child', call(*args, pidfile, ok=False))
		state = subprocess.run(['ps', '-o', 'stat=', '-p', pidfile.read_text()],
			text=True, capture_output=True).stdout.strip()
		self.assertTrue(not state or state.startswith('Z'), state)

	def test_linked_references(self):
		bench = self.base / 'b.py'
		bench.write_text("""import json, os, sys
from pathlib import Path
out, iteration, seed, work = sys.argv[1:]
assert os.environ.get('CC') == 'test-compiler'
ref = Path(os.environ['AUTOOPT_REF']) / ('seed-' + seed)
count = int(os.environ.get('AUTOOPT_INNER_REPEATS', '1'))
fault = (Path(iteration) / 'fault').exists() and seed == '2'
answer = 'incorrect' if fault else 'correct'
if Path(iteration).name == '0' and 'AUTOOPT_INNER_REPEATS' not in os.environ:
    ref.write_text(answer)
if fault and (Path(work) / 'corrupt').exists():
    ref.write_text(answer)
(Path(work) / 'inputs' / 'count').write_text(str(count))
(Path(out) / 'metrics.json').write_text(json.dumps({'objective': 5, 'inner_repeats': count,
    'gates': {'errors': int(ref.read_text() != answer)}}))
""")
		command = 'env {} {} b.py {{out}} {{iteration}} {{seed}} {}/{}'.format(
			shlex.quote('AUTOOPT_REF=' + str(self.root / 'reference')), shlex.quote(sys.executable),
			shlex.quote(str(self.work.parent)), shlex.quote(self.work.name))
		call('init', self.work, '--task', 'reference', '--no-gpu', '--copy', bench,
			'--objective', 'time', '--unit', 'ms', '--direction', 'min', '--runs', '3',
			'--tests', 'test -f b.py', '--command', command, '--build-env', 'CC=test-compiler',
			'--gates', '[{"name":"errors","threshold":0,"op":"=="}]')
		(self.root / 'spec.md').write_text('# Timing\n')
		(self.work / 'inputs').mkdir(exist_ok=True)
		config = autoopt.load_config(self.root)
		config['checks'] = {'compare': 'test -f {src}/b.py && touch {reference}/original'}
		autoopt.write_json(self.root / 'config.json', config)
		call(self.root / 'iterations' / '0', runner=True)
		child = self.base / 'linked search'
		root = child / 'autooptimize'
		call('recalibrate', self.work, '--dest', child)
		self.assertEqual((child / 'inputs/count').read_text(), '20')
		call('prove', child, '--make', 'same')
		self.assertIn('errors 0 pass', call('prove', child))
		call('width', child, '--counts', '1', '--reps', '1')
		self.assertIn('missing linked seed references', call(root / 'iterations/0',
			'--runs', '4', runner=True, ok=False))
		call('new', child, '--id', '1', '--parent', '0', '--title', 'fault', '--category', 'MICRO')
		directory = root / 'iterations/1'
		(directory / 'fault').touch()
		(child / 'corrupt').touch()
		# Interrupt at the last verification, after all three seeds and tests.
		hook = """import sys
sys.path.insert(0, sys.argv[1])
import experiments, run_iteration
check = experiments.check_reference
def interrupt(root):
    from pathlib import Path
    if len(list(Path(sys.argv[2]).glob('runs/seed-*/metrics.json'))) == 3:
        sys.exit(71)
    return check(root)
experiments.check_reference = interrupt
run_iteration.main([sys.argv[2]])
"""
		for interrupted in [True, False]:
			if interrupted:
				done = subprocess.run([sys.executable, '-c', hook, SCRIPTS, directory],
					capture_output=True, text=True, timeout=60)
				self.assertEqual(done.returncode, 71, done.stderr)
			else:
				self.assertIn('references changed', call(directory, runner=True, ok=False))
			self.assertFalse(list(directory.glob('runs/seed-*/commit')))
			self.assertFalse((directory / 'unit-tests/result.json').exists())
			self.assertFalse((directory / 'check.json').exists())
			for seed in range(3):
				name = 'reference/seed-{}'.format(seed)
				self.assertEqual((self.root / name).read_text(), 'correct')
				self.assertEqual((root / name).read_text(), 'incorrect' if seed == 2 else 'correct')
				(root / name).write_text('correct')
		(child / 'corrupt').rename(child / 'disabled')
		self.assertNotIn('already done', call(directory, runner=True))
		self.assertEqual(autoopt.load_result(root, 1)['status'], 'gate-failed')
		self.assertEqual((self.work / 'inputs/count').read_text(), '1')

	def test_recalibration(self):
		self.fixture(repo=True)
		args = ['recalibrate', self.work, '--id', 'A1', '--json']
		dest = self.base / 'linked search'
		preview = json.loads(call(*args))
		self.assertEqual(preview['inner_repeats'], 50)
		self.assertFalse(dest.exists())
		before = (self.root / 'state.json').read_bytes()
		run = json.loads(call(*args, '--dest', dest))
		self.assertEqual(run['baseline']['median'], 2)
		self.assertEqual(before, (self.root / 'state.json').read_bytes())
		linked = dest / 'autooptimize'
		self.assertEqual(autoopt.compare_base_commit(linked), autoopt.compare_base_commit(self.root))
		self.assertEqual(autoopt.load_result(linked, 0)['commit'], preview['commit'])
		self.assertEqual(autoopt.load_result(linked, 0)['tests']['scope'], 'full')
		self.assertIn('exists', call(*args, '--dest', dest, ok=False))
		self.assertFalse(json.loads(call('recalibrate', dest, '--json'))['needed'])
		saved = (linked / 'config.json').read_bytes()
		config = json.loads(saved)
		config.pop('inner_repeats')
		autoopt.write_json(linked / 'config.json', config)
		self.assertIn('must match the count', call('tradeoffs', dest, ok=False))
		(linked / 'config.json').write_bytes(saved)
		call('prove', dest, '--make', 'same')
		self.assertIn('compare pass', call('prove', dest))
		call('config', dest, '--set', 'after.budget_iterations=1', '--reason', 'One more trial')
		self.assertIn('One more trial', str(autoopt.spec_added((linked / 'spec.md').read_text())))
		for prefix in ['echo', 'printf "%s\\n"']:
			call('config', dest, '--set', 'checks.time=test -d {src} && '
				+ prefix + ' "$AUTOOPT_INNER_REPEATS"', '--reason', 'Test the repeat count')
			config = autoopt.load_config(linked)
			probe = autoopt.fill(config['checks']['time'], src=str(dest))
			self.assertEqual(subprocess.check_output(probe, shell=True, text=True).strip(), '50')
		second = self.base / 'second link'
		call('recalibrate', dest, '--dest', second, '--target-ms', '400')
		chain = second / 'autooptimize'
		spec = (chain / 'spec.md').read_text()
		self.assertEqual(spec.count('## Linked timing search'), 1)
		self.assertIn('Time 200 calls per seed', spec)
		self.assertIn('One more trial', str(autoopt.spec_added(spec)))
		settings = json.loads((chain / 'config.json').read_text())
		for cmd in [settings['command'], settings['checks']['time']]:
			self.assertNotIn('export AUTOOPT_INNER_REPEATS=', cmd)
		self.assertEqual(settings['inner_repeats'], 200)
		(linked / 'reference' / 'changed').write_text('bad')
		self.assertIn('references changed', call(linked / 'iterations' / '0',
			runner=True, ok=False))
		(linked / 'linked.json').rename(linked / 'saved.json')
		self.assertIn('linked.json is missing', call('recalibrate', dest, ok=False))

	def test_comparison_cache_integrity(self):
		self.fixture()
		(self.root / 'reference/input').write_text('2')
		child = self.base / 'linked'
		call('recalibrate', self.work, '--id', '0', '--dest', child)
		root = child / 'autooptimize'
		call('new', child, '--id', '1', '--parent', '0', '--title', 'wrong', '--category', 'MICRO')
		directory = root / 'iterations/1'
		(directory / 'speed').write_text('5')
		compare = root / 'checks/compare.py'
		compare.write_text("""import os, sys
from pathlib import Path
src, ref = map(Path, sys.argv[1:])
root = Path(__file__).resolve().parents[1]
data = root / 'reference/input'
write = os.environ.get('AUTOOPT_WRITE_REFERENCE')
if write and (root / 'fault').exists():
    data.write_text('1')
answer = str(int((src / 'speed').read_text()) * int(data.read_text()))
if write:
    (ref / 'original').write_text(answer)
elif (root / 'verify-fault').exists():
    data.write_text('1')
sys.exit(0 if answer == (ref / 'original').read_text() else 1)
""")
		manifest = root / 'reference/checks/manifest.json'
		before = manifest.read_bytes()
		output = root / 'reference/checks/outputs/original'
		original = output.read_bytes()
		(root / 'fault').touch()
		self.assertIn('references changed', call(directory, runner=True, ok=False))
		self.assertEqual(manifest.read_bytes(), before)
		for flags in [('--reference',), ('--id', '0')]:
			self.assertIn('references changed', call('check', child, *flags, ok=False))
		self.assertEqual(manifest.read_bytes(), before)
		# Start with good inputs and corrupt them during the write or the
		# subsequent self-check. Neither can publish over the previous cache.
		for phase, next_phase in [('fault', 'verify-fault'), ('verify-fault', 'disabled')]:
			(root / 'reference/input').write_text('2')
			self.assertIn('references changed', call('check', child, '--reference', ok=False))
			self.assertEqual(manifest.read_bytes(), before)
			self.assertEqual(output.read_bytes(), original)
			(root / phase).rename(root / next_phase)
		(root / 'reference/input').write_text('2')
		call(directory, runner=True)
		self.assertEqual(autoopt.load_result(root, 1)['status'], 'gate-failed')
		self.assertEqual(autoopt.load_state(root)['root'], 0)
		self.assertEqual((root / 'reference/checks/outputs/original').read_text(), '20')
		self.assertEqual(json.loads(manifest.read_text())['linked_reference'],
			experiments.check_reference(root))

	def test_accepted_harness(self):
		config = self.fixture(repo=True)
		config['checks'].pop('compare')
		autoopt.write_json(self.root / 'config.json', config)
		bench = self.root / 'harness/bench.py'
		bench.write_text(BENCH.replace("'objective': value", "'objective': value * 100"))
		call('harness', self.work, '--accept', '--reason', 'New benchmark')
		rows = json.loads(call('tradeoffs', self.work, '--id', '1', '--json'))['rows']
		self.assertIn('benchmark harness changed', rows[0]['reasons'])
		dash = scan.RunScanner(str(self.root)).snapshot()
		self.assertTrue(all('benchmark harness changed' in row['tradeoff']['retest']
			for row in dash['iterations']))
		self.assertTrue(all(row.get('stale') for row in dash['iterations']))
		for command in ['recalibrate', 'ablate']:
			self.assertIn('harness changed', call(command, self.work, '--id', '1', ok=False))
		directory = self.root / 'iterations/1'
		self.assertIn('was measured before the harness changed',
			call(directory, runner=True, ok=False))
		self.assertNotIn('already done', call(self.root / 'iterations/0', runner=True))
		self.assertNotIn('already done', call(directory, runner=True))
		updated = autoopt.load_result(self.root, 1)
		self.assertEqual(updated['objective']['median'], 200)
		self.assertEqual(updated['keep']['verdict'], 'pass', updated['keep'])
		self.assertIn('already done', call(directory, runner=True))

	def test_current_evidence(self):
		self.fixture(repo=True)

		def check(reason):
			cli = json.loads(call('tradeoffs', self.work, '--id', 'A2', '--json'))
			row = next(r for r in cli['rows'] if r['id'] == 'A2')
			dashboard = scan.RunScanner(str(self.root)).snapshot()
			entry = next(r for r in dashboard['iterations'] if r['id'] == 2)['tradeoff']
			self.assertEqual(entry['retest'], cli['reference_retest'])
			self.assertEqual(entry['retest'], row['reasons'])
			self.assertEqual(row['outcome'], 'retest' if reason else 'shortlist')
			if reason:
				self.assertIn(reason, entry['retest'])

		check(None)
		for name, reason in [('checks/compare.py', 'fresh compare required'),
				('harness/bench.py', 'benchmark harness changed')]:
			path = self.root / name
			before = path.read_text()
			path.write_text(before + '\n# changed\n')
			check(reason)
			path.write_text(before)
		saved_check = self.root / 'iterations/2/check.json'
		save = saved_check.read_bytes()
		saved_check.write_text('{')
		check('fresh compare required')
		saved_check.write_bytes(save)
		path = self.root / 'iterations/2/result.json'
		before = path.read_text()
		for reason in ['full tests required', 'incomplete seeds', 'paired confirmation required']:
			record = json.loads(before)
			if reason == 'full tests required':
				record['tests']['scope'] = 'subset'
			elif reason == 'incomplete seeds':
				record['runs'].pop()
				record['n_runs'] -= 1
			else:
				record['keep'] = {'verdict': 'fail', 'screen_verdict': 'pass'}
			autoopt.write_json(path, record)
			check(reason)
			for command in ['recalibrate', 'ablate']:
				self.assertIn(reason, call(command, self.work, '--id', 'A2', ok=False))
		path.write_text(before)
		marker = self.root / 'iterations/2/runs/.measurement_id'
		started = marker.read_text()
		marker.write_text('interrupted')
		check('measurement not finished')
		marker.write_text(started)
		one = self.root / 'iterations/1'
		(one / 'src/speed').write_text('3')
		call(one, runner=True)
		out = self.base / 'report'
		self.assertIn('divergent history', call('ablate', self.work, '--id', 'A2',
			'--out', out, ok=False))
		self.assertFalse(out.exists())
		src = self.root / 'iterations/2/src'
		(src / 'speed').write_text('5')
		autoopt.git('-C', str(src), '-c', 'user.name=Test', '-c', 'user.email=t@localhost',
			'commit', '-qam', 'unmeasured edit')
		check('measured commit no longer matches branch')
		(self.root / 'linked.json').write_text('{}')
		self.assertIn('no valid original baseline', call('tradeoffs', self.work, ok=False))

	def test_writer_sources(self):
		folder = Path(scan.__file__).parent
		sources = {(folder / name).resolve() for name in monitor_writer.SOURCES}
		used = {Path(module.__file__).resolve() for module in vars(scan).values()
			if isinstance(module, types.ModuleType)
			and getattr(module, '__file__', None)}
		scripts = folder.parent.resolve()
		self.assertEqual({str(path) for path in used
			if scripts in path.parents} - {str(path) for path in sources}, set())
		copies = self.base / 'copies'
		copies.mkdir()
		for at, name in enumerate(('old.py', 'new.py')):
			(copies / name).write_text('x')
			os.utime(copies / name, (100 + at, 100 + at))
		with patch.object(monitor_writer, 'HERE', str(copies)), \
				patch.object(monitor_writer, 'SOURCES', ('old.py', 'new.py')):
			before = monitor_writer.code_version()
			self.assertEqual(monitor_writer.code_version(), before)
			os.utime(copies / 'old.py', (100.5, 100.5))
			self.assertNotEqual(monitor_writer.code_version(), before)

	def test_excluded_outputs(self):
		self.fixture(repo=True)
		for i in (3, 4, 5):
			call('new', self.work, '--id', str(i), '--parent', str(i - 1) if i != 5 else '0',
				'--title', 'trial', '--category', 'MICRO')
			directory = self.root / 'iterations' / str(i)
			if i in (3, 5):
				(directory / 'src/cache.generated').write_text('generated\n')
			if i == 3:
				(directory / 'src/speed').write_text('1')
			if i == 4:
				(directory / 'src/redundant').write_text('unused\n' * 20)
			call(directory, runner=True)
		call('config', self.work, '--set', 'after.build_outputs=["*.generated"]',
			'--reason', 'Generated build files')
		out = self.base / 'report'
		self.assertIn('0 comparisons', call('ablate', self.work, '--id', 'A5', '--out', out))
		self.assertFalse(out.exists())
		data = json.loads(call('ablate', self.work, '--id', 'A4', '--max-steps', '1',
			'--max-loss-pct', '2', '--out', out, '--json'))
		self.assertEqual(data['removed'], [4], data)
		self.assertNotIn('cache.generated', Path(data['patch']).read_text())
		for entry in (data['reference'], data['trials'][0]):
			evidence = entry['evidence']
			self.assertEqual(evidence['commit'], evidence['proposed'])
			self.assertTrue(evidence['gates']['errors']['pass'])
			self.assertEqual(evidence['tests']['scope'], 'full')
			self.assertEqual(evidence['compare']['verdict'], 'pass')
			self.assertGreaterEqual(len(evidence['logs']), 6)
			self.assertTrue(all((out / path).is_file() for path in evidence['logs']))

	def test_ablation_reference_and_diagnostics(self):
		bench = BENCH.replace('info = ', "if (Path(src)/'cache.generated').exists(): value = 0.5\ninfo = ")
		compare = COMPARE.replace('src, ref =', """if os.environ.get('FAIL_WRITE'):
    print('diagnostic to retain')
    print('failed')
    sys.exit(2)
src, ref =""")
		with patch.dict(globals(), BENCH=bench, COMPARE=compare):
			config = self.fixture(repo=True)
		inputs = self.work / 'inputs'
		inputs.mkdir(exist_ok=True)
		wrapper = inputs / 'cc-wrapper'
		log = inputs / 'cc.log'
		log.write_text('parent\n')
		wrapper.write_text('#!/bin/sh\necho "$PWD" >> "$(dirname "$0")/cc.log"\n')
		wrapper.chmod(0o700)
		config['build_env'] = {'CC': str(wrapper)}
		config['checks']['build'] = 'test -d {src} && "$CC"'
		config['checks']['time'] = 'if test -e {src}/cache.generated; then echo 0.5; else cat {src}/speed; fi'
		autoopt.write_json(self.root / 'config.json', config)
		call('new', self.work, '--id', '3', '--parent', '2', '--title', 'cache', '--category', 'MICRO')
		directory = self.root / 'iterations/3'
		(directory / 'src/cache.generated').write_text('precomputed')
		call(directory, runner=True)
		call('config', self.work, '--set', 'after.build_outputs=["*.generated"]',
			'--reason', 'Generated files')
		before = log.read_bytes()
		args = ['ablate', self.work, '--json', '--max-steps', '1', '--max-loss-pct', '2']
		data = json.loads(call(*args, '--id', '3', '--out', self.base / 'filtered'))
		self.assertEqual(autoopt.load_result(self.root, 3)['objective']['median'], 0.5)
		self.assertEqual(data['reference']['median'], 2)
		trial = data['trials'][0]
		self.assertEqual(trial['against'], data['commit'])
		self.assertEqual(trial['paired']['a_times'], [0.5] * 24)
		self.assertEqual(trial['outcome'], 'keep')
		self.assertIsNone(data['patch'])
		with patch.dict(os.environ, GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='diff.noprefix',
				GIT_CONFIG_VALUE_0='true'):
			data = json.loads(call(*args, '--id', '2', '--out', self.base / 'prefix'))
		self.assertEqual(data['removed'], [2])
		self.assertIn('a/speed', Path(data['patch']).read_text())
		self.assertEqual(log.read_bytes(), before)
		out = self.base / 'failed'
		with patch.dict(os.environ, FAIL_WRITE='1'):
			data = json.loads(call(*args, '--id', '2', '--out', out))
		trial = data['trials'][0]
		self.assertEqual(trial['outcome'], 'check failed')
		logs = trial['evidence']['logs']
		detail = next(path for path in logs if 'reference/checks/write-' in path)
		self.assertIn(detail, trial['reason'])
		self.assertIn('diagnostic to retain', (out / detail).read_text())
		self.assertTrue(all((out / path).is_file() for path in logs))

	def test_ablate(self):
		self.fixture()
		args = ['ablate', self.work, '--id', '2', '--max-loss-pct', '2', '--json']
		self.assertEqual(json.loads(call(*args))['steps'], [2, 1])
		before = (self.root / 'state.json').read_bytes()
		out = self.base / 'trial results'
		data = json.loads(call(*args, '--out', out))
		self.assertEqual(data['removed'], [2], data)
		self.assertEqual(data['trials'][1]['outcome'], 'keep')
		patch = (out / 'reduced.patch').read_text()
		self.assertIn('a/speed', patch)
		self.assertNotIn('a/extra', patch)
		self.assertEqual(before, (self.root / 'state.json').read_bytes())

		config = autoopt.load_config(self.root)
		config['checks']['build'] = 'echo build-failed && exit 1'
		failed = experiments.pair(self.root, config, data['commit'], data['baseline'],
			out / 'failure.log')
		self.assertEqual(failed['verdict'], 'error')
		self.assertIn(failed['log'], failed['summary'])
		self.assertIn('build-failed', (out / failed['log']).read_text())

	def test_repeat_contract(self):
		bench = self.base / 'benchmark.py'
		bench.write_text("""import json, os, sys, time
from pathlib import Path
repeat = int(os.environ.get('AUTOOPT_INNER_REPEATS', '1'))
start = time.perf_counter()
for i in range(repeat):
    total = sum(range(20000))
elapsed = time.perf_counter() - start
(Path(sys.argv[2]) / 'metrics.json').write_text(json.dumps({
    'objective': elapsed / repeat, 'inner_repeats': repeat,
    'gates': {'errors': int(total != 199990000)}}))
""")
		call('init', self.work, '--task', 'timed', '--no-gpu', '--copy', bench,
			'--objective', 'seconds', '--unit', 's', '--direction', 'min',
			'--gates', '[{"name":"errors","threshold":0,"op":"=="}]', '--runs', '3',
			'--command', shlex.quote(sys.executable) + ' benchmark.py {seed} {out}')
		(self.root / 'spec.md').write_text('# Timing study\n')
		zero = self.root / 'iterations' / '0'
		call(zero, runner=True)
		config = json.loads((self.root / 'config.json').read_text())
		child = self.base / 'follow up'
		data = json.loads(call('recalibrate', self.work, '--json', '--target-ms',
			'50', '--dest', child))
		self.assertGreater(data['inner_repeats'], 1)
		self.assertEqual(len(data['baseline']['values']), 3)
		self.assertGreater(data['baseline']['median'], 0)
		self.assertEqual(config, json.loads((self.root / 'config.json').read_text()))
		# A legacy harness ignores the requested inner loop. It cannot supply
		# the new baseline, even if its timing and gates look plausible.
		(zero / 'benchmark.py').write_text(bench.read_text().replace(
			"'inner_repeats': repeat,", ""))
		call(zero, runner=True)
		legacy = self.base / 'legacy'
		self.assertIn('inner_repeats', call('recalibrate', self.work, '--dest',
			legacy, ok=False))
		self.assertEqual(autoopt.load_result(legacy / 'autooptimize', 0)['status'], 'error')

	def test_maximise(self):
		self.root.mkdir(parents=True)
		config = {'task': 'throughput', 'objective': {'direction': 'max', 'name': 'rate'},
			'command': 'measure {seed} {out}', 'observers': [{'name': 'capacity'}]}
		autoopt.write_json(self.root / 'config.json', config)
		for i, median in enumerate((100, 98, 97.99, 102)):
			path = self.root / 'iterations' / str(i)
			path.mkdir(parents=True)
			autoopt.write_json(path / 'result.json', {'id': i, 'stage': 'confirmed',
				'status': 'ok', 'objective': {'median': median}, 'n_runs': 3,
				'runs': [{'seed': s, 'observers': {'capacity': 9 if i == 3 and s == 2
					else 10}} for s in range(3)]})
		data = json.loads(call('tradeoffs', self.work, '--id', '0', '--json',
			'--within-pct', '2', '--min', 'capacity=10'))
		self.assertEqual([r['id'] for r in data['rows'] if r['outcome'] == 'shortlist'],
			['A0', 'A1'])

	def test_decimal_boundary(self):
		self.root.mkdir(parents=True)
		config = {'task': 'time', 'objective': {'direction': 'min', 'name': 'time'},
			'command': 'measure {seed} {out}'}
		autoopt.write_json(self.root / 'config.json', config)
		for i, median in enumerate((0.09, 0.0918, 0.0918001)):
			path = self.root / 'iterations' / str(i)
			path.mkdir(parents=True)
			autoopt.write_json(path / 'result.json', {'id': i, 'stage': 'confirmed',
				'status': 'ok', 'objective': {'median': median}, 'n_runs': 3,
				'runs': [{'seed': s} for s in range(3)]})
		data = json.loads(call('tradeoffs', self.work, '--id', '0', '--json'))
		self.assertEqual([r['outcome'] for r in data['rows']],
			['shortlist', 'shortlist', 'exclude'])

	def test_linked_paths(self):
		old = self.base / 'original'
		old.mkdir()
		alias = self.base / 'alias'
		alias.symlink_to(old, target_is_directory=True)
		config = {'command': 'measure ' + str(old / 'inputs'),
			'checks': {'time': "time '" + str(alias / 'checks') + "'"}}
		child = self.base / 'first child'
		grandchild = self.base / 'second child'
		experiments.relocate(config, alias, child)
		experiments.relocate(config, child, grandchild)
		self.assertEqual(shlex.split(config['command']), ['measure', str(grandchild / 'inputs')])
		self.assertEqual(shlex.split(config['checks']['time']), ['time', str(grandchild / 'checks')])

		escaped = str(child).replace(' ', '\\ ')
		config = {'command': "WORK={} run '--src={}' {}".format(escaped, child, escaped),
			'build_env': {'ROOT': str(child), 'PATH': str(child / 'bin') + ':/usr/bin'}}
		experiments.relocate(config, child, grandchild)
		self.assertEqual(shlex.split(config['command']), ['WORK=' + str(grandchild), 'run',
			'--src=' + str(grandchild), str(grandchild)])
		self.assertEqual(config['build_env']['ROOT'], str(grandchild))
		self.assertEqual(config['build_env']['PATH'], str(grandchild / 'bin') + ':/usr/bin')
		config = {'command': 'env VIRTUAL_ENV={}/inputs/venv {}/inputs/venv/bin/python {}'
			.format(old, old, old), 'build_env': {'CFLAGS': '-I{}/include -L{}/lib'.format(old, old)}}
		experiments.relocate(config, old, child, ['inputs/venv'])
		self.assertEqual(shlex.split(config['command']), ['env', 'VIRTUAL_ENV='
			+ str(old / 'inputs/venv'), str(old / 'inputs/venv/bin/python'), str(child)])
		self.assertEqual(shlex.split(config['build_env']['CFLAGS']),
			['-I' + str(child / 'include'), '-L' + str(child / 'lib')])

		config = {'command': str(old / 'inputs/my venv/bin/python').replace(' ', '\\ ')}
		experiments.relocate(config, old, child, ['inputs/my venv'])
		self.assertEqual(shlex.split(config['command'])[0], str(old / 'inputs/my venv/bin/python'))
		child.mkdir()
		config = {'command': "bash -c 'cd {} && pwd'".format(old)}
		experiments.relocate(config, old, child)
		self.assertEqual(subprocess.check_output(config['command'], shell=True,
			text=True).strip(), str(child))
		with self.assertRaises(SystemExit), patch('sys.stderr'):
			experiments.relocate({'command': 'cd ${WORK:-' + str(old) + '}'}, old, child)

	def test_units(self):
		for unit, scale in [('microseconds', 1e-6), ('us', 1e-6), ('msec', 1e-3),
				('seconds', 1), ('nanoseconds', 1e-9), ('minutes', 60)]:
			self.assertEqual(experiments.seconds({'objective': {'unit': unit}}, 1), scale)

	def test_seed_coverage(self):
		config = {'seed_base': 10, 'runs_per_iteration': 3,
			'observers': [], 'gates': [], 'checks': {'compare': 'probe'}}
		row = {'status': 'ok', 'stage': 'confirmed', 'n_runs': 3,
			'objective': {'median': 1}, 'runs': [{'seed': s} for s in (10, 12, 13)]}
		self.assertEqual(tradeoffs.evidence(config, row)['retest'],
			['incomplete seeds', 'fresh compare required'])
		row['runs'][2]['seed'] = 11
		row['check'] = {'compare': {'verdict': 'pass'}}
		self.assertEqual(tradeoffs.evidence(config, row)['retest'], [])

	def test_margin(self):
		for duration, expected in [(0.101999, True), (0.102, False), (0.102001, False)]:
			pair = {'a_times': [0.1] * 24, 'b_times': [duration] * 24}
			self.assertEqual(experiments.within_margin(pair, 2, 1), expected)
		pair = {'a_times': [1.] * 24, 'b_times': [1.] * 24}
		self.assertFalse(experiments.within_margin(pair, 0, 1))
		self.assertTrue(experiments.within_margin(pair, 2, 5))
		self.assertFalse(experiments.within_margin(dict(pair, stopped_by='deadline'), 2, 5))
		self.assertFalse(experiments.within_margin(dict(pair, b_times=[1.]), 2, 5))

	def test_scout_pythonpath_empty_entries(self):
		(self.work / 'src' / 'pkg').mkdir(parents=True)
		(self.work / 'src' / 'pkg' / '__init__.py').write_text('X = 1\n')
		(self.work / 'tools').mkdir()
		(self.work / 'tools' / '__init__.py').write_text('Y = 2\n')
		(self.work / 'bench').mkdir()
		(self.work / 'bench' / 'run.py').write_text(
			'import pkg, tools\nprint(pkg.X + tools.Y)\n')
		source = str(self.work.resolve())
		work = str((self.base / 'copy').resolve())
		(self.base / 'copy' / 'src').mkdir(parents=True)
		with patch.dict(os.environ, PYTHONPATH=''):
			self.assertEqual(scout.project_environment(source, work)['PYTHONPATH'],
				os.path.join(work, 'src'))
		for value in ('src' + os.pathsep, os.pathsep + 'src',
				'src' + os.pathsep + os.pathsep + 'tools'):
			res = subprocess.run(
				[sys.executable, SCRIPTS / 'autoopt.py', 'scout', '--repo',
					str(self.work), '--runs', '2', '--json', '--', 'bench/run.py'],
				env=dict(os.environ, PYTHONPATH=value), capture_output=True,
				text=True, timeout=30)
			self.assertEqual(res.returncode, 0, res.stderr)
			self.assertEqual(json.loads(res.stdout)['stdout'], 'stable')

	def test_linked_subset_to_full_seconds_total(self):
		self.fixture(repo=True)
		directory = self.root / 'iterations' / '1'
		checkout = directory / 'src'
		commit = autoopt.load_result(self.root, 1)['commit']
		parent_commit = autoopt.load_result(self.root, 0)['commit']
		(directory / 'unit-tests' / 'result.json').unlink()
		config = autoopt.load_config(self.root)
		config['tests'] = {'command': 'true {selected}', 'path': 'tests'}
		pending = {}
		with patch.object(run_iteration, 'select_tests',
				return_value=(['tests/test_one.py'], 'changed')), \
				patch.object(autoopt, 'run_shell', return_value=(0, False)), \
				patch.object(run_iteration.time, 'time', side_effect=[10.0, 10.3, 20.0, 20.4]):
			subset = run_iteration.run_tests(config, str(directory), str(checkout),
				commit, rerun=True, parent_commit=parent_commit, full=False,
				pending=pending)
			full = run_iteration.run_tests(config, str(directory), str(checkout),
				commit, rerun=True, parent_commit=parent_commit, full=True,
				pending=pending)
		record_path = str(directory / 'unit-tests' / 'result.json')
		self.assertFalse(os.path.exists(record_path))
		self.assertEqual(subset['scope'], 'subset')
		self.assertAlmostEqual(subset['seconds_total'], 0.3, places=6)
		self.assertEqual(full['scope'], 'full')
		self.assertAlmostEqual(full['seconds_total'], 0.7, places=6)
		self.assertIs(pending[record_path], full)
		autoopt.flush_pending(pending)
		self.assertEqual(json.loads(Path(record_path).read_text())['seconds_total'],
			full['seconds_total'])


if __name__ == '__main__':
	result = unittest.TextTestRunner(verbosity=2).run(
		unittest.defaultTestLoader.loadTestsFromTestCase(Features))
	failed = len(result.failures) + len(result.errors)
	print('{} passed, {} failed'.format(result.testsRun - failed, failed))
	sys.exit(int(bool(failed)))

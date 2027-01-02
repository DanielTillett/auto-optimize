"""Regression checks for file writes requested by the GPU allocator."""

import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] /
	'skills/auto-optimize-code/scripts'))
import autoopt


class LeaseFileTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.folder = Path(tmp.name).resolve()
		self.mark = self.folder / 'started'
		self.other = self.folder / 'unrelated'
		self.other.write_text('keep')
		self.other.chmod(0o600)

	def test_repeated_acknowledgement(self):
		for _ in range(2):
			autoopt.write_lease_mark(str(self.mark))
		self.assertEqual(self.mark.read_text(), str(os.getpid()))
		self.assertEqual(self.mark.stat().st_mode & 0o777, 0o600)

	def test_unexpected_names(self):
		for path in (str(self.other), 'started', 'relative/started'):
			with self.assertRaises(ValueError):
				autoopt.write_lease_mark(path)
		self.assertEqual(self.other.read_text(), 'keep')

	def test_symlinks_and_hardlinks(self):
		for suffix in ('', '.exit'):
			for hard in (False, True):
				path = self.folder / ('started' + suffix)
				if hard:
					os.link(self.other, path)
				else:
					path.symlink_to(self.other)
				with self.assertRaises(OSError):
					with autoopt.lease_output(str(self.mark), exit_code=bool(suffix)):
						self.fail('opened link')
				self.assertEqual(self.other.read_text(), 'keep')
				path.unlink()

	def test_untrusted_directory(self):
		link = self.folder / 'link'
		link.symlink_to(self.folder)
		with self.assertRaises(OSError):
			autoopt.write_lease_mark(str(link / 'started'))
		self.folder.chmod(0o755)
		with self.assertRaises(PermissionError):
			autoopt.write_lease_mark(str(self.mark))
		self.assertFalse(self.mark.exists())


def main():
	suite = unittest.TestLoader().loadTestsFromTestCase(LeaseFileTests)
	result = unittest.TextTestRunner(stream=sys.stderr).run(suite)
	failed = len(result.failures) + len(result.errors)
	print('\n{} passed, {} failed'.format(result.testsRun - failed, failed))
	return 1 if failed else 0


if __name__ == '__main__':
	sys.exit(main())

"""Exercise the installer in an isolated user home."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]


class Installation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.bin = self.home / ".local/bin"
        self.releases = self.home / ".local/share/nb-toolkit/releases"
        self.old = self.home / "old"
        self.old.mkdir()
        for folder in ("bin", "lib"):
            shutil.copytree(SOURCE / folder, self.old / folder)
        for name in ("install.py", "README.md", "LICENSE"):
            shutil.copyfile(SOURCE / name, self.old / name)
        self.version = self.run_cli(SOURCE / "bin/nb-toolkit").stdout.split()[-1]
        for path in (self.old / "install.py", self.old / "lib/netbird_cli.py"):
            path.write_text(path.read_text().replace(self.version, "0.8.2"))
        self.install(self.old)

    def run_cli(self, command):
        return subprocess.run([sys.executable, "-B", str(command), "--version"],
                              env=dict(os.environ, HOME=str(self.home)), check=True,
                              text=True, capture_output=True)

    def install(self, source=SOURCE, *args, success=True):
        proc = subprocess.run([sys.executable, "-B", str(source / "install.py"), *args],
                              env=dict(os.environ, HOME=str(self.home)), check=False,
                              text=True, capture_output=True)
        self.assertEqual(proc.returncode == 0, success, proc.stderr)
        return proc.stderr

    def targets(self):
        return {p.name: os.readlink(p) for p in self.bin.iterdir() if p.is_symlink()}

    def test_upgrade_reinstall_and_remove(self):
        self.assertEqual(self.run_cli(self.bin / "nb-toolkit").stdout.strip(), "nb-toolkit 0.8.2")
        old = self.targets()
        (self.bin / "nb_login").unlink()
        self.install()
        self.install()
        self.assertEqual(len(self.targets()), 8)
        self.assertEqual(set(self.targets().values()), {str(self.releases / self.version / "bin/nb-toolkit")})
        self.assertEqual(self.run_cli(self.bin / "nb-toolkit").stdout.strip(), "nb-toolkit " + self.version)
        self.assertTrue(Path(old["nb-toolkit"]).is_file())
        self.install(self.old, "--uninstall")
        self.assertEqual(len(self.targets()), 8)
        self.install(SOURCE, "--uninstall")
        self.assertFalse(self.targets())

    def test_conflict_checked_before_switching_any_command(self):
        conflict = self.bin / "nb_logout"
        conflict.unlink()
        conflict.write_text("unrelated")
        old = self.targets()
        self.assertIn("Existing command", self.install(success=False))
        self.assertEqual(conflict.read_text(), "unrelated")
        self.assertEqual(self.targets(), old)
        self.assertFalse((self.releases / self.version).exists())

    def test_unrelated_or_modified_launcher_refused(self):
        link = self.bin / "nb_dns"
        original = link.readlink()
        for target in (SOURCE / "bin/nb-toolkit", self.releases / "1.2.3/bin/nb-toolkit"):
            link.unlink()
            link.symlink_to(target)
            self.assertIn("Existing command", self.install(success=False))
            self.assertEqual(link.readlink(), target)
        link.unlink()
        link.symlink_to(original)
        original.write_text("modified")
        self.assertIn("Existing command", self.install(success=False))
        self.assertEqual(original.read_text(), "modified")

    def test_failed_link_switch_restores_prior_commands(self):
        old = self.targets()
        script = """
from pathlib import Path
import runpy, sys
replace = Path.replace
def fail(self, dest):
    if dest.name == 'nb_peers':
        raise OSError('simulated switch failure')
    return replace(self, dest)
Path.replace = fail
runpy.run_path(sys.argv.pop(), run_name='__main__')
"""
        proc = subprocess.run([sys.executable, "-B", "-c", script, str(SOURCE / "install.py")],
                              env=dict(os.environ, HOME=str(self.home)), check=False, text=True, capture_output=True)
        self.assertIn("simulated switch failure", proc.stderr)
        self.assertEqual(self.targets(), old)
        self.install()

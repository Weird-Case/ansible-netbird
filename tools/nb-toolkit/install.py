"""Install or remove this release for the current Linux user."""
import argparse
import os
from pathlib import Path
import re
import shutil
import tempfile

SOURCE = Path(__file__).resolve().parent
PREFIX = Path.home() / ".local"
RELEASE = PREFIX / "share/nb-toolkit/releases/0.0.8.3"
COMMANDS = ("nb-toolkit", "nb_groups", "nb_peers", "nb_policies", "nb_networks", "nb_dns", "nb_login", "nb_logout")
FILES = ["LICENSE", "README.md", "bin/nb-toolkit"] + [
    f"lib/netbird_{module}.py" for module in
    "auth bulk cli compare delta deploy dns edit inventory keyring live offline snapshot store".split()
]


def previous_launcher(path):
    """Recognize a versioned installation without running its code."""
    release = path.parent.parent
    if (release.parent != RELEASE.parent or path != release / "bin/nb-toolkit"
            or not re.fullmatch(r"\d+\.\d+\.\d+(?:\.\d+|-alpha\.\d+)?", release.name)):
        return False
    cli = release / "lib/netbird_cli.py"
    if any(p.is_symlink() for p in (release, path.parent, path, cli.parent, cli)):
        return False
    return (path.is_file() and cli.is_file()
            and path.read_bytes() == (SOURCE / "bin/nb-toolkit").read_bytes()
            and f'version="nb-toolkit {release.name}"'.encode() in cli.read_bytes())


def switch_links(changes, target):
    """Replace each link atomically, retaining the old release for rollback."""
    if not changes:
        return
    with tempfile.TemporaryDirectory(dir=PREFIX / "bin") as tmp:
        staged = Path(tmp) / "link"
        switched = {}
        try:
            for link, old in changes.items():
                if old is None:
                    link.symlink_to(target)
                else:
                    staged.symlink_to(target)
                    if os.readlink(link) != old:
                        raise OSError(f"Command changed during upgrade: {link}")
                    staged.replace(link)
                switched[link] = old
        except BaseException:
            for link, old in switched.items():
                if link.is_symlink() and os.readlink(link) == str(target):
                    if old is None:
                        link.unlink()
                    else:
                        restore = Path(tmp) / "restore"
                        restore.symlink_to(old)
                        restore.replace(link)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uninstall", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    target = RELEASE / "bin/nb-toolkit"
    links = [PREFIX / "bin" / name for name in COMMANDS]

    def owned(link):
        return link.is_symlink() and os.readlink(link) == str(target)

    if RELEASE.parent.is_symlink() or RELEASE.is_symlink():
        parser.error(f"Unexpected link at {RELEASE}")
    if RELEASE.exists():
        expected = set(FILES) | {"bin", "lib"}
        entries = list(RELEASE.rglob("*"))
        if (any(p.is_symlink() for p in entries)
                or {str(p.relative_to(RELEASE)) for p in entries} != expected
                or any((RELEASE / f).read_bytes() != (SOURCE / f).read_bytes() for f in FILES)):
            parser.error(f"Release contents differ. Inspect {RELEASE} before continuing.")

    if args.uninstall:
        for link in links:
            if owned(link):
                link.unlink()
        if RELEASE.exists():
            for name in FILES:
                (RELEASE / name).unlink()
            for folder in ("bin", "lib", "."):
                (RELEASE / folder).rmdir()
        print("Removed toolkit commands and release. Configuration and history retained.")
        return

    changes = {}
    for link in links:
        if not os.path.lexists(link):
            changes[link] = None
        elif not owned(link):
            old = os.readlink(link) if link.is_symlink() else None
            if not old or not previous_launcher(Path(old)):
                parser.error(f"Existing command at {link}. Inspect it before installing.")
            changes[link] = old
    (PREFIX / "bin").mkdir(parents=True, exist_ok=True)
    if not RELEASE.exists():
        RELEASE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=RELEASE.parent) as tmp:
            stage = Path(tmp) / "release"
            for name in FILES:
                dest = stage / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SOURCE / name, dest)
            (stage / "bin/nb-toolkit").chmod(0o700)
            stage.rename(RELEASE)
    switch_links(changes, target)
    print(f"Installed {RELEASE}")


if __name__ == "__main__":
    main()

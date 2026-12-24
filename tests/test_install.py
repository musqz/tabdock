"""install.sh against a throwaway $HOME (never touches the real browser config or ~/.local)."""
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INSTALL = os.path.join(ROOT, "install.sh")


def files_under(path):
    return sorted(os.path.join(d, f) for d, _, fs in os.walk(path) for f in fs)


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "home")
        os.makedirs(self.home)
        self.layout()

    def layout(self, prefix=None):
        self.prefix = prefix or os.path.join(self.home, ".local")
        self.share = os.path.join(self.prefix, "share", "tabdock")
        self.bin = os.path.join(self.prefix, "bin", "tabdock")
        self.relay = os.path.join(self.share, "lib", "native-host", "tabdock-nmhost")
        self.manifest = os.path.join(self.home, ".mozilla", "native-messaging-hosts", "openbox_sidepanel.json")
        self.config = os.path.join(self.home, ".config", "tabdock", "config.toml")

    def base_env(self):
        # XDG dirs pinned inside the throwaway home: a real one must never be read or receive test files
        return {
            **os.environ,
            "HOME": self.home,
            "XDG_DATA_HOME": os.path.join(self.home, ".local", "share"),
            "XDG_CONFIG_HOME": os.path.join(self.home, ".config"),
            "PATH": os.path.dirname(self.bin) + ":" + os.environ["PATH"],
        }

    def run_install(self, *args, **env):
        return subprocess.run([INSTALL, *args], env={**self.base_env(), **env}, capture_output=True, text=True)

    def test_installs_a_self_contained_working_copy(self):
        done = self.run_install()
        self.assertEqual(done.returncode, 0, done.stderr)
        for rel in ("tabdock", "VERSION", "lib/tabdock/app.py", "lib/tabdock/dock.py", "configs/config.toml",
                    "lib/native-host/tabdock-nmhost"):
            self.assertTrue(os.path.isfile(os.path.join(self.share, rel)), rel)
        self.assertEqual(os.readlink(self.bin), os.path.join(self.share, "tabdock"))
        self.assertTrue(os.access(self.relay, os.X_OK))
        with open(self.manifest) as f:
            manifest = json.load(f)
        self.assertEqual(manifest["path"], self.relay)  # the installed relay, not this checkout
        self.assertEqual(manifest["allowed_extensions"], ["openbox-sidepanel@musqz.local"])
        with open(os.path.join(ROOT, "VERSION")) as f:
            version = f.read().strip()
        ran = subprocess.run([self.bin, "--version"], capture_output=True, text=True)
        self.assertEqual(ran.stdout.strip(), f"tabdock {version}")  # it runs from the installed copy
        self.assertIn("verified", done.stdout)
        self.assertIn("(sleep 5.0s &&", done.stdout)  # the autostart line is printed, not applied

    def test_makes_a_config_to_edit_and_never_overwrites_it(self):
        done = self.run_install()
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(self.config) as f, open(os.path.join(ROOT, "configs", "config.toml")) as example:
            self.assertEqual(f.read(), example.read())  # the example, every option explained
        self.assertRegex(done.stdout, r"installed\s+\S+/\.config/tabdock/config\.toml")
        self.assertIn(f"Settings (side, width, colours, ...): {self.config}", done.stdout)
        with open(os.path.join(self.share, ".installed")) as f:
            self.assertNotIn(self.config, f.read().split("\n"))  # yours: never removed as stale by a later install
        with open(self.config, "a") as f:
            f.write('side = "right"\n')
        with open(self.config) as f:
            mine = f.read()
        again = self.run_install()
        self.assertEqual(again.returncode, 0, again.stderr)
        with open(self.config) as f:
            self.assertEqual(f.read(), mine)
        self.assertRegex(again.stdout, r"kept\s+\S+/config\.toml \(yours, never overwritten")

    def test_a_config_from_before_the_rename_is_not_hidden_behind_a_new_one(self):
        old = os.path.join(self.home, ".config", "openbox-sidepanel", "config.toml")
        os.makedirs(os.path.dirname(old))
        with open(old, "w") as f:
            f.write('side = "right"\n')
        done = self.run_install()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(os.path.exists(self.config))  # the panel would read it instead, with none of your settings
        self.assertIn(f"(your config is still {old}: move it there)", done.stdout)
        self.assertIn(f"Settings (side, width, colours, ...): {old}", done.stdout)

    def test_uninstall_keeps_a_config_with_your_settings(self):
        self.run_install()
        with open(self.config, "a") as f:
            f.write('side = "right"\n')
        removed = self.run_install("--uninstall")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertTrue(os.path.isfile(self.config))
        self.assertRegex(removed.stdout, r"kept\s+\S+/config\.toml \(your settings")
        self.assertFalse(os.path.exists(self.share))  # everything else went

    def test_reinstall_reports_unchanged_then_updated(self):
        self.run_install()
        again = self.run_install()
        self.assertEqual(again.returncode, 0)
        actions = again.stdout.split("Next:")[0]
        self.assertNotRegex(actions, r"(?m)^(installed|updated)\b")  # nothing new on a second run
        self.assertIn("unchanged", actions)
        with open(os.path.join(self.share, "lib", "tabdock", "app.py"), "a") as f:
            f.write("# local edit\n")
        third = self.run_install()
        self.assertRegex(third.stdout, r"updated\s+\S+app\.py")

    def test_stale_files_from_an_older_version_are_removed(self):
        self.run_install()
        stale = os.path.join(self.share, "lib", "tabdock", "gone.py")
        with open(stale, "w") as f:
            f.write("old\n")
        with open(os.path.join(self.share, ".installed"), "a") as f:
            f.write(stale + "\n")
        done = self.run_install()
        self.assertFalse(os.path.exists(stale))
        self.assertIn("removed", done.stdout)

    def test_uninstall_leaves_nothing_behind(self):
        self.run_install()
        subprocess.run([self.bin, "--version"], capture_output=True)  # the installed copy writes __pycache__
        removed = self.run_install("--uninstall")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(os.path.exists(self.share))
        self.assertFalse(os.path.lexists(self.bin))
        self.assertFalse(os.path.exists(self.manifest))
        self.assertFalse(os.path.exists(os.path.dirname(self.config)))  # the config was still the example
        self.assertEqual(files_under(self.home), [])
        again = self.run_install("--uninstall")  # idempotent
        self.assertEqual(again.returncode, 0)

    def test_uninstall_keeps_a_link_that_now_points_elsewhere(self):
        self.run_install()
        elsewhere = os.path.join(self.tmp.name, "other-build", "tabdock")
        os.makedirs(os.path.dirname(elsewhere))
        with open(elsewhere, "w") as f:
            f.write("#!/bin/sh\n")
        os.remove(self.bin)
        os.symlink(elsewhere, self.bin)  # the user repointed the command, e.g. to a dev checkout
        removed = self.run_install("--uninstall")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(os.readlink(self.bin), elsewhere)  # not ours any more: left alone
        self.assertIn("skipped", removed.stdout)
        self.assertFalse(os.path.exists(self.share))  # everything else was still removed

    def test_uninstall_removes_the_manifest_even_without_a_receipt(self):
        self.run_install()
        os.remove(os.path.join(self.share, ".installed"))
        removed = self.run_install("--uninstall")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(os.path.exists(self.manifest))  # it pointed at this install's relay

    def test_uninstall_with_another_prefix_keeps_the_manifest_and_says_why(self):
        self.run_install()
        other = os.path.join(self.tmp.name, "pfx")
        removed = self.run_install("--uninstall", PREFIX=other)
        self.assertEqual(removed.returncode, 0)
        self.assertTrue(os.path.exists(self.manifest))  # belongs to the install under ~/.local
        self.assertIn("kept", removed.stderr)
        self.assertIn(self.relay, removed.stderr)  # tells where it points, so the PREFIX can be found
        self.assertTrue(os.path.isfile(os.path.join(self.share, "tabdock")))  # the real install is untouched

    def test_verifying_the_install_leaves_no_bytecode(self):
        self.run_install()
        stray = [d for d, _, _ in os.walk(self.share) if os.path.basename(d) == "__pycache__"]
        self.assertEqual(stray, [])

    def old_install(self):
        """What install.sh left before the rename to tabdock: share/openbox-sidepanel, bin/sidepanel linking to
        it, its menu entry and the browser manifest, all listed in its receipt, plus bytecode its panel wrote."""
        old_share = os.path.join(self.prefix, "share", "openbox-sidepanel")
        old_bin = os.path.join(self.prefix, "bin", "sidepanel")
        old_entry = os.path.join(self.home, ".local", "share", "applications", "openbox-sidepanel.desktop")
        files = [os.path.join(old_share, rel) for rel in
                 ("sidepanel", "VERSION", "lib/sidepanel/app.py", "lib/native-host/sidepanel-nmhost")]
        for path in (*files, old_entry, os.path.join(old_share, "lib", "sidepanel", "__pycache__", "app.pyc")):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write("old\n")
        os.makedirs(os.path.dirname(old_bin))
        os.symlink(files[0], old_bin)
        os.makedirs(os.path.dirname(self.manifest))
        with open(self.manifest, "w") as f:
            json.dump({"name": "openbox_sidepanel", "path": files[-1]}, f)
        with open(os.path.join(old_share, ".installed"), "w") as f:
            f.write("\n".join([*files, old_bin, self.manifest, old_entry]) + "\n")
        return old_share, old_bin, old_entry

    def test_installing_replaces_an_install_from_before_the_rename(self):
        old_share, old_bin, old_entry = self.old_install()
        done = self.run_install()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(os.path.exists(old_share))
        self.assertFalse(os.path.lexists(old_bin))
        self.assertFalse(os.path.exists(old_entry))
        with open(self.manifest) as f:
            self.assertEqual(json.load(f)["path"], self.relay)  # the same manifest, for the new relay
        self.assertEqual(self.run_install("--uninstall").returncode, 0)
        self.assertEqual(files_under(self.home), [])  # nothing of the old install is left for anyone to find

    def test_uninstall_also_removes_an_install_from_before_the_rename(self):
        _, old_bin, _ = self.old_install()
        removed = self.run_install("--uninstall")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(os.path.lexists(old_bin))
        self.assertEqual(files_under(self.home), [])

    def test_says_where_the_old_command_is_still_started(self):
        openbox = os.path.join(self.home, ".config", "openbox")
        os.makedirs(openbox)
        with open(os.path.join(openbox, "autostart"), "w") as f:
            f.write("picom &\n(sleep 5.0s && ~/.local/bin/sidepanel) &         # Sidepanel\n")
        with open(os.path.join(openbox, "rc.xml"), "w") as f:
            f.write("<command>openbox-sidepanel.sh</command>\n<command>sidepanel</command>\n")
        done = self.run_install()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("sidepanel", done.stderr)
        self.assertIn(os.path.join(openbox, "autostart") + ":2:", done.stderr)
        self.assertIn(os.path.join(openbox, "rc.xml") + ":2:", done.stderr)
        self.assertNotIn(":1:", done.stderr)  # picom, and a name that merely contains it
        with open(os.path.join(openbox, "autostart"), "w") as f:
            f.write("(sleep 5.0s && ~/.local/bin/tabdock) &\n")
        os.remove(os.path.join(openbox, "rc.xml"))
        self.assertEqual(self.run_install().stderr, "")  # updated: nothing to say

    def test_whole_package_tree_is_installed(self):
        # a checkout with a subpackage and a non-.py data file the installer has never heard of
        checkout = os.path.join(self.tmp.name, "checkout")
        for rel in ("install.sh", "tabdock", "VERSION"):
            os.makedirs(os.path.dirname(os.path.join(checkout, rel)), exist_ok=True)
            shutil.copy2(os.path.join(ROOT, rel), os.path.join(checkout, rel))
        for sub in ("lib", "configs", "extension", "man"):
            shutil.copytree(os.path.join(ROOT, sub), os.path.join(checkout, sub), ignore=shutil.ignore_patterns("__pycache__"))
        os.makedirs(os.path.join(checkout, "lib", "tabdock", "newpkg"))
        for rel in ("newpkg/__init__.py", "newpkg/data.css"):
            with open(os.path.join(checkout, "lib", "tabdock", rel), "w") as f:
                f.write("x\n")
        done = subprocess.run([os.path.join(checkout, "install.sh")], env=self.base_env(), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        for rel in ("newpkg/__init__.py", "newpkg/data.css"):
            self.assertTrue(os.path.isfile(os.path.join(self.share, "lib", "tabdock", rel)), rel)

    def test_installs_the_man_page_and_removes_it_again(self):
        self.assertEqual(self.run_install().returncode, 0)
        page = os.path.join(self.home, ".local", "share", "man", "man1", "tabdock.1")
        with open(page) as f:
            text = f.read()
        with open(os.path.join(ROOT, "VERSION")) as f:
            version = f.read().strip()
        self.assertIn(f'TABDOCK 1 "{version}"', text)
        self.assertNotIn("@VERSION@", text)
        self.assertEqual(self.run_install("--uninstall").returncode, 0)
        self.assertFalse(os.path.exists(page))

    def test_installs_a_menu_entry_and_removes_it_again(self):
        self.assertEqual(self.run_install().returncode, 0)
        entry = os.path.join(self.home, ".local", "share", "applications", "tabdock.desktop")
        with open(entry) as f:
            text = f.read()
        self.assertIn(f"Exec={self.bin}\n", text)  # absolute: launchers do not share your shell's PATH
        icon = re.search(r"^Icon=(.*)$", text, re.M).group(1)
        self.assertEqual(icon, "tabdock")
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".local", "share", "icons", "hicolor", "scalable", "apps", "tabdock.svg")))
        self.assertNotIn("@", text)  # every placeholder was filled
        if shutil.which("desktop-file-validate"):
            checked = subprocess.run(["desktop-file-validate", entry], capture_output=True, text=True)
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertEqual(self.run_install("--uninstall").returncode, 0)
        self.assertFalse(os.path.exists(entry))
        self.assertEqual(files_under(self.home), [])

    def exec_as_a_launcher_reads_it(self):
        entry = os.path.join(self.home, ".local", "share", "applications", "tabdock.desktop")
        with open(entry) as f:
            value = re.search(r"^Exec=(.*)$", f.read(), re.M).group(1)
        return shlex.split(value.replace("%%", "%"))  # quoting first, then the %% -> % field-code rule

    def test_menu_entry_survives_awkward_paths(self):
        for name in ("a&b", "my home", "100%", "semi;colon", "it's"):
            with self.subTest(home=name):
                self.home = os.path.join(self.tmp.name, name)
                os.makedirs(self.home)
                self.layout()
                done = self.run_install()
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.exec_as_a_launcher_reads_it(), [self.bin])  # one word: the real path

    def test_a_character_a_menu_entry_cannot_express_skips_only_that_entry(self):
        self.home = os.path.join(self.tmp.name, "dollar$ign")
        os.makedirs(self.home)
        self.layout()
        done = self.run_install()
        self.assertEqual(done.returncode, 0, done.stderr)  # the rest of the install is unaffected
        self.assertIn("menu entry", done.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".local", "share", "applications")))
        self.assertTrue(os.path.exists(self.manifest))
        self.assertEqual(self.run_install("--uninstall").returncode, 0)

    def test_replaces_an_identical_hand_copied_launcher(self):
        # what happens when the launcher is copied to ~/.local/bin by hand: it cannot find its files
        os.makedirs(os.path.dirname(self.bin))
        shutil.copy2(os.path.join(ROOT, "tabdock"), self.bin)
        broken = subprocess.run([self.bin, "--version"], capture_output=True, text=True)
        self.assertNotEqual(broken.returncode, 0)

        done = self.run_install()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("hand-copied", done.stdout)
        self.assertTrue(os.path.islink(self.bin))
        self.assertEqual(os.readlink(self.bin), os.path.join(self.share, "tabdock"))
        self.assertEqual(subprocess.run([self.bin, "--version"], capture_output=True).returncode, 0)
        removed = self.run_install("--uninstall")
        self.assertEqual(removed.returncode, 0)
        self.assertFalse(os.path.lexists(self.bin))  # it is ours now and goes away with the install

    def test_launcher_without_its_files_explains_instead_of_a_traceback(self):
        alone = os.path.join(self.tmp.name, "alone")
        os.makedirs(alone)
        shutil.copy2(os.path.join(ROOT, "tabdock"), alone)
        ran = subprocess.run([os.path.join(alone, "tabdock")], capture_output=True, text=True)
        self.assertEqual(ran.returncode, 1)
        self.assertIn("install.sh", ran.stderr)
        self.assertNotIn("Traceback", ran.stderr)

    def test_refuses_to_replace_a_foreign_command(self):
        os.makedirs(os.path.dirname(self.bin))
        with open(self.bin, "w") as f:
            f.write("#!/bin/sh\necho mine\n")
        done = self.run_install()
        self.assertEqual(done.returncode, 1)
        self.assertIn("already exists", done.stderr)
        with open(self.bin) as f:
            self.assertIn("echo mine", f.read())

    def test_ampersand_in_the_install_path(self):
        # bash 5.2 expands '&' in a pattern-substitution replacement unless patsub_replacement is off
        self.home = os.path.join(self.tmp.name, "a&b")
        os.makedirs(self.home)
        self.layout()
        done = self.run_install()
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(self.manifest) as f:
            self.assertEqual(json.load(f)["path"], self.relay)

    def test_prefix_override(self):
        self.layout(prefix=os.path.join(self.tmp.name, "pfx"))
        done = self.run_install(PREFIX=self.prefix)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.share, "tabdock")))
        with open(self.manifest) as f:  # manifests are per-user whatever the prefix
            self.assertEqual(json.load(f)["path"], self.relay)

    def test_bad_flag(self):
        self.assertEqual(self.run_install("--bogus").returncode, 2)
        self.assertFalse(os.path.exists(self.share))


if __name__ == "__main__":
    unittest.main()

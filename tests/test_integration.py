"""Integration tests: install, network loss, remove, uninstall/reinstall and trash handling,
run inside a disposable Docker container (see dockerenv.py). Slow (several minutes); skipped if Docker
is not usable. Set GDRIVE_NO_DOCKER=1 to skip them on purpose.

Fake clouds in the container: test1 = WebDAV on localhost (the network can be cut),
test2 = a plain folder (alias remote), good for trash/purge semantics.
"""
import time
import unittest

from . import dockerenv

CONTAINER = dockerenv.Container()

RESET = r"""
systemctl --user stop tray-a tray-b 'rclone-drive@*.service' 2>/dev/null
pkill -9 -f '^python3 .*/gdrive tray$' 2>/dev/null
for m in ~/Drive/*; do fusermount3 -uz "$m" 2>/dev/null; done
while sudo iptables -D OUTPUT -o lo -p tcp --dport 8080 -j DROP 2>/dev/null; do :; done
systemctl --user reset-failed 2>/dev/null
rm -rf ~/.config/gdrive-cuentas ~/.config/rclone ~/Drive ~/.cache/rclone ~/.local/state/gdrive ~/.local/bin/gdrive \
       ~/.config/systemd/user/rclone-drive@.service ~/.config/systemd/user/default.target.wants \
       ~/.config/autostart/es.silver.GdriveBandeja.desktop ~/.local/share/applications/es.silver.GdriveBandeja.desktop \
       ~/.local/share/icons/hicolor/scalable/apps/es.silver.GdriveBandeja.svg ~/cloud ~/cloud2
mkdir -p ~/cloud ~/cloud2 ~/.config/gdrive-cuentas
printf 'RCLONE_DRIVE_CLIENT_ID=dummy\nRCLONE_DRIVE_CLIENT_SECRET=dummy\n' > ~/.config/gdrive-cuentas/cliente.env
chmod 600 ~/.config/gdrive-cuentas/cliente.env
systemctl --user daemon-reload
systemctl --user restart fakecloud
sleep 1
"""

INSTALL = "cd ~/gdrive && ./install.sh"
WEBDAV_ACCOUNT = ("rclone config create test1 webdav url http://127.0.0.1:8080 vendor other >/dev/null && "
                  "echo 'test1 test1@example.com' >> ~/.config/gdrive-cuentas/cuentas.txt && "
                  "gdrive add test1 >/dev/null && ls ~/Drive/test1 >/dev/null")
FOLDER_ACCOUNT = ("rclone config create test2 alias remote /home/tester/cloud2 >/dev/null && "
                  "echo 'test2 test2@example.com' >> ~/.config/gdrive-cuentas/cuentas.txt && "
                  "gdrive add test2 >/dev/null && ls ~/Drive/test2 >/dev/null")
START_TRAY = "systemd-run --user --unit={unit} --quiet xvfb-run -a $HOME/.local/bin/gdrive tray; sleep 6"
DIAGNOSTICS = ("echo '--- gdrive list'; gdrive list 2>&1 | head -8; echo '--- log'; "
               "tail -12 ~/.local/state/gdrive/gdrive.log 2>&1 | cut -c1-200; echo '--- mounts'; mount | grep -c rclone")


def setUpModule():
    if not dockerenv.docker_available():
        raise unittest.SkipTest("Docker is not available (or GDRIVE_NO_DOCKER is set)")
    CONTAINER.start()


def tearDownModule():
    if dockerenv.docker_available():
        CONTAINER.stop()


class IntegrationBase(unittest.TestCase):
    def setUp(self):
        r = CONTAINER.sh(RESET)
        self.assertEqual(r.returncode, 0, "could not reset the container:\n" + r.stdout)

    # -- helpers -----------------------------------------------------------
    def sh(self, script, timeout=300):
        return CONTAINER.sh(script, timeout)

    def ok(self, script, msg=None):
        r = self.sh(script)
        if r.returncode:
            self.fail(f"{msg or script}\n(exit {r.returncode})\n{r.stdout}\n{self.sh(DIAGNOSTICS).stdout}")
        return r

    def fails(self, script, msg=None):
        r = self.sh(script)
        if r.returncode == 0:
            self.fail(f"expected failure but succeeded: {msg or script}\n{r.stdout}")
        return r

    def wait(self, condition, seconds, msg):
        waited = 0
        while True:
            if self.sh(condition, timeout=60).returncode == 0:
                return
            if waited >= seconds:
                self.fail(f"timeout after {seconds}s waiting for: {msg}\n{self.sh(DIAGNOSTICS).stdout}")
            time.sleep(2)
            waited += 2

    def install(self):
        self.ok(INSTALL + " >/dev/null")

    def webdav_account(self):
        self.install()
        self.ok(WEBDAV_ACCOUNT)

    def folder_account(self):
        self.install()
        self.ok(FOLDER_ACCOUNT)

    def refuses(self, script, msg):
        """The script must exit with 1 (a refusal), not just fail."""
        r = self.sh(script)
        self.assertEqual(r.returncode, 1, f"{msg}\n{r.stdout}")
        return r


class TestInstall(IntegrationBase):
    def test_fresh_install_puts_everything_in_place(self):
        self.ok(INSTALL + " >/dev/null")
        for path in (".local/bin/gdrive", ".config/systemd/user/rclone-drive@.service",
                     ".config/autostart/es.silver.GdriveBandeja.desktop",
                     ".local/share/applications/es.silver.GdriveBandeja.desktop",
                     ".local/share/icons/hicolor/scalable/apps/es.silver.GdriveBandeja.svg"):
            self.ok(f"test -e ~/{path}", f"missing: {path}")

    def test_second_install_changes_nothing(self):
        self.install()
        r = self.ok(INSTALL)
        self.assertNotIn("service changed", r.stdout)

    def test_unit_tests_pass_inside_the_container(self):
        self.ok("cd ~/gdrive && python3 -W ignore -m unittest discover -s tests -t . -p 'test_gdrive.py'")


class TestNetworkLoss(IntegrationBase):
    def test_offline_write_is_queued_and_uploads_when_the_network_returns(self):
        self.webdav_account()
        self.ok("gdrive list | grep -q 'Up to date'")
        self.ok("systemctl --user stop fakecloud; head -c 3000000 /dev/urandom > ~/Drive/test1/f.bin; sleep 10")
        self.ok("gdrive list | grep -q 'Uploading 1'", "the offline write should be queued")
        self.fails("gdrive pending", "'gdrive pending' should report it")
        self.ok("systemctl --user start fakecloud")
        self.wait("cmp -s ~/Drive/test1/f.bin ~/cloud/f.bin", 90, "queued file uploads by itself")
        self.wait("gdrive pending", 60, "nothing pending afterwards")

    def test_remove_refuses_while_something_is_pending(self):
        self.webdav_account()
        self.ok("systemctl --user stop fakecloud; head -c 3000000 /dev/urandom > ~/Drive/test1/f.bin; sleep 10")
        self.refuses("echo n | gdrive remove test1 >/dev/null 2>&1", "remove must refuse with pending uploads")
        self.ok("mount | grep -q 'Drive/test1 '", "the mount must be untouched")

    def test_upload_survives_a_long_outage_with_dropped_packets(self):
        self.webdav_account()
        self.ok("sudo iptables -I OUTPUT -o lo -p tcp --dport 8080 -j DROP")
        self.ok("head -c 4000000 /dev/urandom > ~/Drive/test1/f.bin; sleep 40")
        self.ok("gdrive list | grep -q 'Uploading 1'", "still queued after 40 s without network")
        self.ok("sudo iptables -D OUTPUT -o lo -p tcp --dport 8080 -j DROP")
        self.wait("cmp -s ~/Drive/test1/f.bin ~/cloud/f.bin", 120, "upload completes after the outage")
        self.wait("gdrive pending", 60, "nothing pending afterwards")


class TestSuspendAndFlakyNetwork(IntegrationBase):
    """Approximations of a laptop suspending or a wifi that comes and goes."""

    def test_flaky_network_while_files_keep_being_written(self):
        self.webdav_account()
        for i in range(3):
            self.ok(f"systemctl --user stop fakecloud; head -c 500000 /dev/urandom > ~/Drive/test1/f{i}.bin; sleep 4; "
                    "systemctl --user start fakecloud; sleep 4")
        for i in range(3):
            self.wait(f"cmp -s ~/Drive/test1/f{i}.bin ~/cloud/f{i}.bin", 90, f"f{i}.bin reached the cloud intact")
        self.wait("gdrive pending", 60, "nothing pending afterwards")

    def test_freezing_the_whole_machine_like_a_suspend_loses_nothing(self):
        self.webdav_account()
        self.ok("head -c 300000 /dev/urandom > ~/Drive/test1/before.bin")
        self.wait("test -e ~/cloud/before.bin", 60, "first file uploaded")
        # a write is queued (no network) and then the machine "suspends" for a while
        self.ok("sudo iptables -I OUTPUT -o lo -p tcp --dport 8080 -j DROP; "
                "head -c 2000000 /dev/urandom > ~/Drive/test1/during.bin; sleep 5")
        self.addCleanup(CONTAINER.unpause)
        CONTAINER.pause()
        time.sleep(25)
        CONTAINER.unpause()
        # resumes with the network still down for a moment, then it returns
        self.ok("sleep 5; sudo iptables -D OUTPUT -o lo -p tcp --dport 8080 -j DROP")
        self.wait("cmp -s ~/Drive/test1/during.bin ~/cloud/during.bin", 120, "queued file uploads after resuming")
        self.ok("head -c 300000 /dev/urandom > ~/Drive/test1/after.bin")
        self.wait("cmp -s ~/Drive/test1/after.bin ~/cloud/after.bin", 90, "new writes work after resuming")
        self.wait("gdrive pending", 60, "nothing pending afterwards")
        self.ok("mount | grep -q 'Drive/test1 '", "the mount is still there")


class TestRemove(IntegrationBase):
    def test_refuses_while_a_process_is_inside_the_folder(self):
        self.webdav_account()
        self.refuses("( cd ~/Drive/test1 && exec sleep 600 ) & sleep 1; echo n | gdrive remove test1 >/dev/null 2>&1; "
                     "rc=$?; kill %1; exit $rc", "remove must refuse with a process inside")

    def test_force_removes_even_with_pending_items_and_loses_them(self):
        self.webdav_account()
        self.ok("systemctl --user stop fakecloud; head -c 1000000 /dev/urandom > ~/Drive/test1/lost.bin; sleep 8")
        self.ok("echo y | gdrive remove test1 --force >/dev/null 2>&1")
        self.ok("systemctl --user start fakecloud; sleep 2")
        self.fails("test -e ~/cloud/lost.bin", "the pending file must never reach the cloud")
        self.fails("mount | grep -q 'Drive/test1 '", "the mount must be gone")
        self.fails("rclone listremotes | grep -q test1", "the remote must be gone")
        self.fails("grep -q test1 ~/.config/gdrive-cuentas/cuentas.txt", "the account must be unregistered")
        self.fails("test -d ~/.cache/rclone/vfsMeta/test1", "the cache must be gone")

    def test_clean_removal_does_not_touch_the_cloud(self):
        self.webdav_account()
        self.ok("echo hello > ~/Drive/test1/ok.txt")
        self.wait("test -e ~/cloud/ok.txt", 60, "file uploaded")
        self.wait("gdrive pending", 60, "nothing pending")
        self.ok("echo y | gdrive remove test1 >/dev/null 2>&1")
        self.ok("test -e ~/cloud/ok.txt", "the cloud must keep the file")


class TestUninstall(IntegrationBase):
    def test_refuses_with_pending_items_and_removes_nothing(self):
        self.webdav_account()
        self.ok("systemctl --user stop fakecloud; head -c 1000000 /dev/urandom > ~/Drive/test1/pend.bin; sleep 8")
        self.refuses("cd ~/gdrive && printf 'n\\nn\\n' | ./uninstall.sh >/dev/null 2>&1", "uninstall must refuse")
        self.ok("test -e ~/.local/bin/gdrive", "nothing may be removed")

    def test_force_keeping_accounts_then_reinstall_resumes_the_pending_upload(self):
        self.webdav_account()
        self.ok("systemctl --user stop fakecloud; head -c 1000000 /dev/urandom > ~/Drive/test1/pend.bin; sleep 8")
        self.ok("cd ~/gdrive && printf 'n\\n' | ./uninstall.sh --force >/dev/null 2>&1")
        for path in (".local/bin/gdrive", ".config/systemd/user/rclone-drive@.service",
                     ".config/autostart/es.silver.GdriveBandeja.desktop"):
            self.fails(f"test -e ~/{path}", f"should be removed: {path}")
        self.fails("mount | grep -q 'Drive/test1 '", "the mount must be stopped")
        self.ok("test -s ~/.config/gdrive-cuentas/cuentas.txt", "accounts must be kept")
        self.ok("systemctl --user start fakecloud; " + INSTALL + " >/dev/null && gdrive add test1 >/dev/null")
        self.ok("mount | grep -q 'Drive/test1 '", "gdrive add must reactivate the kept account")
        self.wait("test -e ~/cloud/pend.bin", 90, "the upload left in the cache resumes after reinstalling")
        self.wait("gdrive pending", 60, "nothing pending")

    def test_deleting_accounts_removes_config_folders_and_remotes(self):
        self.webdav_account()
        self.wait("gdrive pending", 30, "nothing pending")
        # slow answers: Python's input() swallows everything already waiting on a pipe
        self.ok("cd ~/gdrive && (echo y; sleep 3; echo y; sleep 3; echo y) | ./uninstall.sh >/dev/null 2>&1")
        self.fails("test -d ~/.config/gdrive-cuentas", "config folder must be gone")
        self.fails("test -d ~/Drive/test1", "account folder must be gone")
        self.fails("rclone listremotes | grep -q test1", "remote must be gone")


class TestTrash(IntegrationBase):
    """What GNOME does on Delete (move to .Trash-<uid>) must end in the cloud trash, with .Trash-1000 gone."""

    def gnome_trash(self, name, folder):
        self.ok(f"cd ~/Drive/test2 && echo uno > {name}.txt && mkdir {folder} && echo dos > {folder}/inside.txt")
        self.wait(f"test -e ~/cloud2/{name}.txt && test -e ~/cloud2/{folder}/inside.txt", 60, "files reached the cloud")
        self.ok(f"cd ~/Drive/test2 && mkdir -p .Trash-1000/files .Trash-1000/info && "
                f"printf '[Trash Info]\\n' > .Trash-1000/info/{name}.txt.trashinfo && "
                f"mv {name}.txt {folder} .Trash-1000/files/")

    def test_tray_icon_starts_without_errors(self):
        self.folder_account()
        self.ok(START_TRAY.format(unit="tray-a"))
        self.ok("grep -q 'Tray icon started' ~/.local/state/gdrive/gdrive.log")
        self.fails("grep -q Unhandled ~/.local/state/gdrive/gdrive.log", "no unhandled errors in the log")

    def test_deleted_items_leave_the_cloud_and_the_trash_folder_is_removed(self):
        self.folder_account()
        self.ok(START_TRAY.format(unit="tray-a"))
        self.gnome_trash("a1", "da1")
        self.wait('test -z "$(ls -A ~/cloud2)"', 150, "items sent away and .Trash-1000 removed from the cloud")

    def test_work_resumes_after_the_icon_is_killed_half_way(self):
        self.folder_account()
        self.ok(START_TRAY.format(unit="tray-a"))
        self.gnome_trash("b1", "db1")
        self.ok("pkill -9 -f '^python3 .*/gdrive tray$'; systemctl --user stop tray-a; sleep 8")
        self.ok("test -e ~/cloud2/.Trash-1000/files/b1.txt", "work must be left half-done while the icon is dead")
        self.ok(START_TRAY.format(unit="tray-b"))
        self.wait('test -z "$(ls -A ~/cloud2)"', 150, "after restarting the icon the work continues and finishes")


if __name__ == "__main__":
    unittest.main()

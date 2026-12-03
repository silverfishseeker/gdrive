"""Throw-away Docker container used by test_integration.py.

Builds tests/docker/Dockerfile (Ubuntu with systemd and a user session), starts it, copies the repo in
and offers sh() to run bash as the user "tester" inside it. Nothing here depends on any conversation or
on files outside the repo. The container is --privileged (systemd, FUSE and cutting the network need
it), so it is only meant for these tests.
"""
import atexit
import os
import shutil
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
DOCKER_DIR = os.path.join(HERE, "docker")
IMAGE = "gdrive-test"
PREFIX = "gdrive-test-"

FAKECLOUD_UNIT = """\
[Unit]
Description=Fake cloud (WebDAV on localhost)
[Service]
ExecStart=/usr/local/bin/rclone serve webdav /home/tester/cloud --addr 127.0.0.1:8080
Restart=always
"""


def docker_available():
    """True if the docker CLI exists and the daemon answers (the user may lack permission)."""
    if os.environ.get("GDRIVE_NO_DOCKER") or not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def _run(cmd, **kw):
    return subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)


class Container:
    def __init__(self):
        self.name = f"{PREFIX}{os.getpid()}"

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        _run(["docker", "build", "-q", "-t", IMAGE, DOCKER_DIR], check=True)
        stale = _run(["docker", "ps", "-aq", "--filter", f"name={PREFIX}"]).stdout.split()
        if stale:
            _run(["docker", "rm", "-f", *stale])
        atexit.register(self.stop)
        _run(["docker", "run", "-d", "--name", self.name, "--privileged", "--cgroupns=host",
              "--tmpfs", "/run", "--tmpfs", "/run/lock", "-v", "/sys/fs/cgroup:/sys/fs/cgroup:rw", IMAGE],
             check=True)
        self._wait(["systemctl", "is-active", "multi-user.target"], "systemd")
        self._root("loginctl", "enable-linger", "tester")
        self._wait(["test", "-S", "/run/user/1000/bus"], "the user session")
        self._root("mkdir", "-p", "/home/tester/gdrive")
        tar = subprocess.Popen(["tar", "-C", REPO, "--exclude=.git", "--exclude=__pycache__", "-cf", "-", "."],
                               stdout=subprocess.PIPE)
        subprocess.run(["docker", "cp", "-", f"{self.name}:/home/tester/gdrive"], stdin=tar.stdout, check=True)
        tar.wait()
        self._root("chown", "-R", "tester:tester", "/home/tester/gdrive")
        r = self.sh("mkdir -p ~/.config/systemd/user ~/cloud ~/cloud2 && cat > ~/.config/systemd/user/fakecloud.service "
                    f"<<'EOF'\n{FAKECLOUD_UNIT}EOF\nsystemctl --user daemon-reload")
        if r.returncode:
            raise RuntimeError("could not prepare the container:\n" + r.stdout)

    def stop(self):
        _run(["docker", "rm", "-f", self.name])

    def pause(self):
        """Freeze every process in the container (like a suspend: time keeps running outside)."""
        _run(["docker", "pause", self.name], check=True)

    def unpause(self):
        _run(["docker", "unpause", self.name])

    def _root(self, *cmd):
        _run(["docker", "exec", self.name, *cmd], check=True)

    def _wait(self, cmd, what, seconds=40):
        for _ in range(seconds):
            if _run(["docker", "exec", self.name, *cmd]).returncode == 0:
                return
            time.sleep(1)
        raise RuntimeError(f"timeout waiting for {what} in the container")

    # -- running things ----------------------------------------------------
    def sh(self, script, timeout=300):
        """Run a bash script as "tester" in the container. stdout and stderr come back merged."""
        cmd = ["docker", "exec", "-u", "tester", "-e", "XDG_RUNTIME_DIR=/run/user/1000",
               "-e", "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus", "-e", "HOME=/home/tester",
               "-w", "/home/tester", self.name, "bash", "-lc", script]
        try:
            return _run(cmd, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            return subprocess.CompletedProcess(cmd, 124, (e.stdout or "") + "\n[timeout]", None)

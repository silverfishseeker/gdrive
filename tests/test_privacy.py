"""Guards the public repo: no Google secrets, and nothing listed in the git-ignored
tests/private-patterns.txt (e.g. personal test accounts), in tracked files or in the git history.
Failures name the file or commit, never the matched text."""
import os
import re
import subprocess
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRIVADOS = os.path.join(RAIZ, "tests", "private-patterns.txt")
SECRETOS = {
    "Google client secret": r"GOCSPX-[A-Za-z0-9_-]{10,}",
    "Google client ID": r"[0-9]{6,}-[a-z0-9]{10,}\.apps\.googleusercontent\.com",
    "OAuth access token": r"\bya29\.[A-Za-z0-9_-]{20,}",
    "OAuth refresh token": r"\b1//[A-Za-z0-9_-]{20,}",
}


def git(*args):
    r = subprocess.run(["git", "-C", RAIZ, *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return r.returncode, r.stdout.decode("utf-8", "replace")


def patrones_privados():
    try:
        with open(PRIVADOS, encoding="utf-8") as f:
            return [l.strip() for l in f if l.strip() and not l.lstrip().startswith("#")]
    except FileNotFoundError:
        return []


class TestPrivacidad(unittest.TestCase):
    def setUp(self):
        if git("rev-parse", "--git-dir")[0]:
            self.skipTest("not a git repository")
        self.patrones = [(f"private pattern #{i + 1}", p) for i, p in enumerate(patrones_privados())]
        self.todos = list(SECRETOS.items()) + self.patrones

    def buscar(self, texto):
        return [nombre for nombre, rx in self.todos if re.search(rx, texto, re.IGNORECASE)]

    def test_tracked_files_have_no_secrets_or_private_data(self):
        malos = []
        for nombre in git("ls-files")[1].splitlines():
            try:
                with open(os.path.join(RAIZ, nombre), encoding="utf-8") as f:
                    texto = f.read()
            except (OSError, UnicodeDecodeError):
                continue
            malos += [f"{nombre}: {que}" for que in self.buscar(texto)]
        self.assertEqual(malos, [], "forbidden content in tracked files")

    def test_git_history_has_no_secrets_or_private_data(self):
        malos = []
        for bloque in re.split(r"(?m)^commit (?=[0-9a-f]{40}$)", git("log", "--all", "-p")[1])[1:]:
            malos += [f"commit {bloque[:8]}: {que}" for que in self.buscar(bloque)]
        self.assertEqual(malos, [], "forbidden content in the git history")

    def test_the_private_list_itself_is_not_tracked(self):
        self.assertNotIn("tests/private-patterns.txt", git("ls-files")[1].split())


if __name__ == "__main__":
    unittest.main()

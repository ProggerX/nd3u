"""CLI helper tests for the nd3u executable (stdlib only, no GTK required)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import MockNavidrome  # noqa: E402

_ND3U_MODULE = None


def load_nd3u_module():
    global _ND3U_MODULE
    if _ND3U_MODULE is None:
        loader = importlib.machinery.SourceFileLoader("nd3u_cli", str(ROOT / "nd3u"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        _ND3U_MODULE = module
    return _ND3U_MODULE


class CliHelperTests(unittest.TestCase):
    def test_parser_accepts_playlist_flags(self):
        parser = load_nd3u_module().build_parser()
        args = parser.parse_args(["--list-playlists"])
        self.assertTrue(args.list_playlists)
        args = parser.parse_args(["--print-playlist-m3u", "pl1"])
        self.assertEqual(args.print_playlist_m3u, "pl1")
        args = parser.parse_args(["--cli", "--playlists", "--stdout"])
        self.assertTrue(args.cli)
        self.assertTrue(args.playlists)
        self.assertTrue(args.stdout)

    def test_playlist_tsv_and_fzf_resolution(self):
        mod = load_nd3u_module()
        playlist = {"id": "pl1", "name": "Road Trip", "ownerName": "tester", "songCount": 3}
        line = mod._playlist_tsv_line(playlist)
        self.assertEqual(line, "pl1\ttester\tRoad Trip\t3")
        self.assertEqual(mod._resolve_fzf_playlist(line + "\n", [playlist]), playlist)
        self.assertEqual(mod._resolve_fzf_playlist("Road Trip (tester)\n", [playlist]), playlist)
        self.assertEqual(mod._resolve_fzf_playlist("Road Trip\n", [playlist]), playlist)
        self.assertEqual(mod._resolve_fzf_playlist("pl1\n", [playlist]), playlist)
        self.assertIsNone(mod._resolve_fzf_playlist("", [playlist]))
        self.assertEqual(mod._playlist_subtitle(playlist), "Playlist · 3 tracks")
        self.assertEqual(
            mod._playlist_subtitle({"name": "x", "songCount": 1, "ownerName": ""}),
            "Playlist · 1 track",
        )
        self.assertEqual(mod._playlist_display(playlist), "Road Trip (tester)")


class ClipboardTests(unittest.TestCase):
    def test_wayland_copy_forces_plain_text_mime(self):
        mod = load_nd3u_module()
        calls: list[tuple[list[str], dict]] = []

        def fake_which(name: str) -> str | None:
            return f"/usr/bin/{name}" if name in {"wl-copy", "xclip"} else None

        def fake_run(cmd: list[str], **kwargs):
            calls.append((cmd, kwargs))
            return subprocess.CompletedProcess(cmd, 0)

        env = {"WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0"}
        with (
            mock.patch.object(mod.shutil, "which", side_effect=fake_which),
            mock.patch.object(mod.subprocess, "run", side_effect=fake_run),
            mock.patch.dict(mod.os.environ, env, clear=True),
        ):
            ok, detail = mod._copy_to_clipboard("#EXTM3U\n#PLAYLIST:Test\n")

        self.assertTrue(ok)
        self.assertEqual(detail, "wl-copy, xclip")
        self.assertEqual(
            [cmd for cmd, _ in calls],
            [
                ["wl-copy", "--type", "text/plain;charset=utf-8"],
                ["xclip", "-selection", "clipboard"],
            ],
        )
        self.assertEqual(calls[0][1]["input"], b"#EXTM3U\n#PLAYLIST:Test\n")


class CliPlaylistIntegrationTests(unittest.TestCase):
    def _env(self, mock_srv: MockNavidrome, tmp: str) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            {
                "ND3U_SERVER": mock_srv.url,
                "ND3U_USERNAME": mock_srv.username,
                "ND3U_PASSWORD": mock_srv.password,
                "ND3U_CONFIG": str(Path(tmp) / "config.json"),
                "ND3U_CACHE": str(Path(tmp) / "cache"),
            }
        )
        return env

    def _run(self, args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / "nd3u"), *args],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )

    def test_list_and_print_playlist_commands(self):
        with tempfile.TemporaryDirectory() as tmp, MockNavidrome() as mock_srv:
            env = self._env(mock_srv, tmp)
            listed = self._run(["--list-playlists"], env)
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertEqual(
                listed.stdout.splitlines(),
                [
                    "pl3\ttester\tAlpha\t2",
                    "pl2\tother\tChill\t0",
                    "pl1\ttester\tRoad Trip\t3",
                ],
            )

            printed = self._run(["--print-playlist-m3u", "pl1"], env)
            self.assertEqual(printed.returncode, 0, printed.stderr)
            lines = printed.stdout.splitlines()
            self.assertEqual(lines[0], "#EXTM3U")
            self.assertEqual(lines[1], "#PLAYLIST:Road Trip")
            urls = [line for line in lines if line.startswith("http")]
            self.assertEqual([parse_qs(urlsplit(url).query)["id"][0] for url in urls], ["sg0", "sga", "sg0"])
            self.assertEqual([parse_qs(urlsplit(url).query)["id"][0] for url in urls].count("sg0"), 2)

            missing = self._run(["--print-playlist-m3u", "missing"], env)
            self.assertEqual(missing.returncode, 1)
            self.assertIn("404", missing.stderr)

    def test_cli_playlists_with_fzf_stdout(self):
        with tempfile.TemporaryDirectory() as tmp, MockNavidrome() as mock_srv:
            env = self._env(mock_srv, tmp)
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            fake_fzf = bin_dir / "fzf"
            fake_fzf.write_text(
                f"#!{sys.executable}\n"
                "import sys\n"
                "lines = [line for line in sys.stdin.read().splitlines() if line.strip()]\n"
                "print(next(line for line in lines if 'Road Trip' in line))\n",
                encoding="utf-8",
            )
            fake_fzf.chmod(0o755)
            env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")

            picked = self._run(["--cli", "--playlists", "--stdout"], env)
            self.assertEqual(picked.returncode, 0, picked.stderr)
            self.assertTrue(picked.stdout.startswith("#EXTM3U\n#PLAYLIST:Road Trip\n"))
            urls = [line for line in picked.stdout.splitlines() if line.startswith("http")]
            self.assertEqual(
                [parse_qs(urlsplit(url).query)["id"][0] for url in urls],
                ["sg0", "sga", "sg0"],
            )


if __name__ == "__main__":
    unittest.main()

"""プラグインの配布物と、隔離先でのCodex CLIによる導入を検証する。"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
MARKETPLACE = Path(".agents/plugins/marketplace.json")
PLUGIN = Path("plugins/agentrc")
MANIFEST = Path(".codex-plugin/plugin.json")
SKILL = Path("skills/delegation/SKILL.md")
PACKAGE_FILES = {MANIFEST, SKILL}
PLUGIN_ID = "agentrc@agentrc"
CODEX = shutil.which("codex")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class PluginPackage(unittest.TestCase):
    def test_marketplace_resolves_to_the_bundled_plugin(self):
        for path in (ROOT / MARKETPLACE, *(ROOT / MARKETPLACE).parents[:2], ROOT / PLUGIN, ROOT / "plugins"):
            self.assertFalse(path.is_symlink(), path)
        marketplace = read_json(ROOT / MARKETPLACE)
        self.assertEqual(marketplace["name"], "agentrc")
        entry, = marketplace["plugins"]
        self.assertEqual(entry["name"], "agentrc")
        self.assertEqual(entry["source"]["source"], "local")
        self.assertEqual(entry["source"]["path"], f"./{PLUGIN.as_posix()}")

    def test_package_contains_only_declared_files(self):
        package = ROOT / PLUGIN
        files = set()
        for path in package.rglob("*"):
            self.assertFalse(path.is_symlink(), path)
            if not path.is_dir():
                self.assertTrue(path.is_file(), path)
                files.add(path.relative_to(package))
        self.assertEqual(files, PACKAGE_FILES)
        manifest = read_json(package / MANIFEST)
        self.assertEqual(manifest["name"], "agentrc")
        self.assertTrue(manifest["version"].strip())
        self.assertTrue(manifest["description"].strip())
        skills = manifest.get("skills", "./skills/")
        if isinstance(skills, str):
            skills = [skills]
        self.assertEqual([Path(path) for path in skills], [Path("skills")])
        for component in ("hooks", "mcpServers", "apps"):
            self.assertNotIn(component, manifest)

    def test_skill_metadata_and_local_links(self):
        package = ROOT / PLUGIN
        for relative in sorted(PACKAGE_FILES - {MANIFEST}):
            path = package / relative
            content = path.read_text(encoding="utf-8")
            if relative == SKILL:
                header = re.match(r"\A---\n(.+?)\n---\n(.+)", content, re.DOTALL)
                self.assertIsNotNone(header, path)
                self.assertRegex(header[1], r"(?m)^name: delegation\s*$")
                self.assertRegex(header[1], r"(?m)^description:[ \t]*\S")
                self.assertTrue(header[2].strip(), path)
            for link in re.findall(r"\]\(([^)\s]+)\)", content):
                if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", link) or link.startswith("#"):
                    continue
                destination = (path.parent / link.split("#", 1)[0]).resolve()
                self.assertTrue(destination.is_relative_to(package), (path, link))
                self.assertTrue(destination.is_file(), (path, link))


@unittest.skipUnless(CODEX, "Codex CLIがPATHにありません")
class PluginCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="agentrc-plugin-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "marketplace source"
        self.target = self.root / "codex config"
        self.work = self.root / "work"
        home = self.root / "home"
        for directory in (self.target, self.work, home):
            directory.mkdir()
        self.home = home
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(home),
            "CODEX_HOME": str(self.target),
            "TMPDIR": str(self.root),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_STATE_HOME": str(home / ".local/state"),
        }
        (self.source / MARKETPLACE).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / MARKETPLACE, self.source / MARKETPLACE)
        shutil.copytree(ROOT / PLUGIN, self.source / PLUGIN, symlinks=True)

    def invoke(self, *args):
        result = subprocess.run(
            [CODEX, *args], cwd=self.work, env=self.env,
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, f"{args}\n{result.stderr}")
        return json.loads(result.stdout)

    def skill_is_visible(self):
        prompt = self.invoke("debug", "prompt-input")
        return any(
            "agentrc:delegation" in content.get("text", "")
            for item in prompt if item.get("type") == "message"
            for content in item.get("content", [])
        )

    def register_and_install(self):
        registration = self.invoke("plugin", "marketplace", "add", str(self.source), "--json")
        self.assertEqual(registration["marketplaceName"], "agentrc")
        install = self.invoke("plugin", "add", PLUGIN_ID, "--json")
        self.assertEqual(install["pluginId"], PLUGIN_ID)
        return Path(install["installedPath"])

    def remove_plugin_and_marketplace(self):
        self.invoke("plugin", "remove", PLUGIN_ID, "--json")
        self.invoke("plugin", "marketplace", "remove", "agentrc", "--json")

    def test_install_discovery_and_removal(self):
        self.assertFalse(self.skill_is_visible())
        installed = self.register_and_install()
        self.assertTrue(installed.resolve().is_relative_to(self.target), installed)
        for relative in PACKAGE_FILES:
            self.assertEqual((installed / relative).read_bytes(), (self.source / PLUGIN / relative).read_bytes())
        self.assertTrue(self.skill_is_visible())

        self.remove_plugin_and_marketplace()
        self.assertFalse(installed.exists())
        self.assertFalse(self.skill_is_visible())
        marketplaces = self.invoke("plugin", "marketplace", "list", "--json")
        self.assertEqual(marketplaces["marketplaces"], [])

    def test_preserves_existing_assets(self):
        config = self.target / "config.toml"
        settings = 'model = "gpt-6.2-sol"\nmodel_reasoning_effort = "medium"\n'
        config.write_text(settings, encoding="utf-8")
        fixtures = {
            self.target / "agents/reviewer.toml": b'name = "reviewer"\n',
            self.target / "AGENTS.md": b"Personal project rules\n",
            self.target / "hooks.json": b'{"hooks":{}}\n',
            self.target / "skills/retrospective/SKILL.md": b"Old personal skill\n",
            self.home / ".codex-retrospective" / ("a" * 32 + ".json"): b'{"kind":"implementation"}\n',
        }
        for path, data in fixtures.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o600)

        for step in (self.register_and_install, self.remove_plugin_and_marketplace):
            with self.subTest(step=step.__name__):
                step()
                for setting, value in tomllib.loads(settings).items():
                    self.assertEqual(tomllib.loads(config.read_text(encoding="utf-8"))[setting], value)
                for path, data in fixtures.items():
                    self.assertEqual(path.read_bytes(), data, path)
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600, path)


if __name__ == "__main__":
    unittest.main(verbosity=2)

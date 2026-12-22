"""Formatting and recovery checks for synthetic YAML edits."""
from pathlib import Path
import tempfile
import unittest

from netbird_edit import edit
from netbird_store import Store, files, parse, yaml


@unittest.skipUnless(yaml, "requires controller PyYAML")
class Formatting(unittest.TestCase):
    def change(self, text, *ops):
        return edit({"config.yml": text}, list(ops))["config.yml"]

    def test_group_append_preserves_blank_lines_and_comments(self):
        text = ("---\n# readers\nnetbird_groups:\n- name: 'Readers'  # quoted\n  state: present\n"
                "\n- name: Writers\n  state: present\n\n# footer\n")
        op = dict(kind="group", name="Guests")
        result = self.change(text, op)
        self.assertEqual(result, text.replace("\n# footer", "- name: Guests\n  state: present\n\n# footer"))
        self.assertEqual(self.change(result, op), result)

    def test_batch_edits_same_position_and_quoted_scalar(self):
        text = ("netbird_groups:\n  - name: Readers\n    state: 'present'  # keep\n"
                "\n  - name: Other  # final")
        result = self.change(text, dict(kind="group", name="Readers", remove=True),
                             dict(kind="group", name="Other"), dict(kind="group", name="New"))
        self.assertEqual(result, text.replace("'present'", "'absent'") +
                         "\n    state: present\n  - name: New\n    state: present")

    def test_nested_removal_and_update_with_duplicate_names(self):
        text = ("netbird_dns_zones:\n- name: Test\n  state: present\n  records:\n"
                "    - {name: app, type: A, content: 192.0.2.1}\n"
                "    # other record\n    - name: 'app'\n      type: TXT\n      content: old # keep\n")
        op = dict(kind="record", name="app", parent="Test")
        result = self.change(text, dict(op, remove=True, match=dict(type="A")),
                             dict(op, match=dict(type="TXT"), set=dict(content="new")))
        self.assertEqual(result, text.replace("    - {name: app, type: A, content: 192.0.2.1}\n", "")
                         .replace("old #", "new #"))

    def test_last_removal_and_other_sections(self):
        text = ("netbird_policies:\n- name: Example\n  rules:\n  - name: Allow\n    enabled: true\n"
                "\n# unrelated\nnetbird_groups: [ {name: 'Other'} ]\n")
        result = self.change(text, dict(kind="rule", name="Allow", parent="Example", remove=True))
        self.assertEqual(parse(result)["netbird_policies"][0]["rules"], [])
        self.assertEqual(result.split("# unrelated")[1], text.split("# unrelated")[1])

    def test_flow_value_and_type_sensitive_changes(self):
        text = "netbird_groups: [{name: 'Test', enabled: 1, state: present}] # inline\n"
        result = self.change(text, dict(kind="group", name="Test", set=dict(enabled=True)))
        self.assertEqual(result, text.replace("enabled: 1", "enabled: true"))

    def test_empty_document_and_null_value(self):
        op = dict(kind="group", name="Test")
        path = "access_control/groups.yml"
        result = edit({path: "--- # header\n...\n"}, [op])[path]
        self.assertEqual(result, "--- # header\nnetbird_groups:\n- name: Test\n  state: present\n...\n")
        text = "netbird_groups:\n- name: Test\n  state: # note\n"
        self.assertEqual(self.change(text, op), text.replace("state:", "state: present"))

    def test_append_after_terminal_block_scalar(self):
        for style in ("|", ">", "|+", ">2", "|-", ">+2"):
            for ending in ("", "\n"):
                with self.subTest(style=style, ending=ending):
                    text = ("netbird_groups:\n- name: First\n  state: present\n"
                            f"  description: {style} # keep\n    hello\n    world" + ending)
                    result = self.change(text, dict(kind="group", name="Second"))
                    rows = parse(result)["netbird_groups"]
                    self.assertEqual(rows[0], parse(text)["netbird_groups"][0])
                    self.assertIn("# keep", result)
                    self.assertEqual(rows[1]["name"], "Second")

    def test_replace_then_edit_children_in_one_batch(self):
        text = ("netbird_networks:\n- name: Test\n  state: present\n  resources:\n"
                "  - name: First\n  - name: Second\n\n# footer\n")
        for size in (1, 2, 3):
            with self.subTest(size=size):
                rows = [dict(name=f"New{i}") for i in range(size)]
                result = self.change(text, dict(kind="network", name="Test", set=dict(resources=rows)),
                                     dict(kind="resource", parent="Test", name="New0",
                                          set=dict(description="changed")))
                expected = [dict(name=f"New{i}") for i in range(size)]
                expected[0]["description"] = "changed"
                self.assertEqual(parse(result)["netbird_networks"][0]["resources"], expected)
                self.assertTrue(result.endswith("\n\n# footer\n"))

    def test_remove_standalone_sequence_marker(self):
        for kind, section, field in (("resource", "networks", "resources"),
                                     ("record", "dns_zones", "records"),
                                     ("rule", "policies", "rules")):
            prefix = f"netbird_{section}:\n- name: Test\n  {field}:\n"
            rows = ["  - # first\n    name: one\n    groups:\n    - Readers\n",
                    "  -\n    name: two\n", "  - name: three\n"]
            for i, name in enumerate(("one", "two", "three")):
                with self.subTest(kind=kind, name=name):
                    text = prefix + "".join(rows)
                    result = self.change(text, dict(kind=kind, name=name, parent="Test", remove=True))
                    self.assertEqual(result, text.replace(rows[i], ""))

    def test_alias_edit_refused(self):
        text = "netbird_groups:\n- name: Test\n  peers: &peers []\n- name: Other\n  peers: *peers\n"
        with self.assertRaisesRegex(ValueError, "aliases"):
            self.change(text, dict(kind="group", name="Test"))

    def test_crlf_restore_exact_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            store = Store(root / "config", root / "state")
            store.root.mkdir()
            path = store.root / "groups.yml"
            raw = b"---\r\nnetbird_groups:\r\n- name: Readers\r\n\r\n# end\r\n"
            path.write_bytes(raw)
            old = files(store.root)
            changed = edit(old, [dict(kind="group", name="New")])
            key = store.commit("edit", old, changed)
            self.assertEqual(path.read_bytes(), raw.replace(b"\r\n# end", b"- name: New\r\n  state: present\r\n\r\n# end"))
            store.commit("restore", changed, store.load(key))
            self.assertEqual(path.read_bytes(), raw)

"""Static wiring checks for the users editor, duplicates sort and danger-button consistency."""
import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..", "media_manager")
STATIC = os.path.join(ROOT, "web", "static")


def _read(*parts):
    with open(os.path.join(STATIC, *parts)) as fh:
        return fh.read()


def _edit_modal(js):
    start = js.index("window.editUser = function")
    return js[start:js.index("window.deleteUser = function")]


class TestUserEditModal(unittest.TestCase):
    def setUp(self):
        self.js = _read("js", "admin_users.js")
        self.modal = _edit_modal(self.js)
        self.css = _read("css", "main.css")

    def test_footer_is_sticky(self):
        self.assertIn('class="modal-footer-sticky"', self.modal)
        self.assertRegex(self.css, r"\.modal-footer-sticky \{[^}]*position: sticky;[^}]*bottom: 0")

    def test_every_field_is_labelled(self):
        inputs = re.findall(r"<(?:input|select)\b[^>]*>", self.modal)
        self.assertGreaterEqual(len(inputs), 8)
        for tag in inputs:
            if 'type="checkbox"' in tag:
                continue  # wrapped by its own <label>
            ident = re.search(r'id="([^"]+)"', tag)
            self.assertIsNotNone(ident, tag)
            labelled = f'for="{ident.group(1)}"' in self.modal or "aria-label=" in tag
            self.assertTrue(labelled, f"unlabelled field: {tag}")

    def test_role_preset_selector_with_custom(self):
        self.assertIn('id="eu-preset"', self.modal)
        self.assertIn("custom", self.modal.lower())
        self.assertIn("permissionPresetOptions", self.js)

    def test_user_search_above_ten(self):
        self.assertIn("admin-users-search", self.js)
        self.assertRegex(self.js, r"users\.length\s*>\s*10")


class TestPresetsMatchServerBits(unittest.TestCase):
    def _py_bits(self):
        with open(os.path.join(ROOT, "permissions.py")) as fh:
            src = fh.read()
        return {m.group(1): int(m.group(2)) for m in re.finditer(r"^([A-Z_]+)\s*=\s*(\d+)\b", src, re.M)}

    def _js_presets(self):
        js = _read("js", "utils.js")
        block = re.search(r"window\.PERMISSION_PRESETS = \{(.*?)\n\};", js, re.S).group(1)
        out = {}
        for m in re.finditer(r"(\w+):\s*\[([^\]]*)\]", block):
            out[m.group(1)] = [n.strip().strip("'") for n in m.group(2).split(",") if n.strip()]
        return out

    def test_defs_match_python_constants(self):
        py = self._py_bits()
        js = _read("js", "utils.js")
        pairs = re.findall(r"\{ bit: (\d+), key: '(\w+)'", js)
        self.assertEqual(len(pairs), 7)
        for bit, key in pairs:
            self.assertEqual(py[key.upper()], int(bit), key)

    def test_presets_map_to_expected_bits(self):
        py = self._py_bits()
        presets = self._js_presets()
        want = {
            "requester": ["ADD"],
            "trusted": ["ADD", "AUTO_APPROVE"],
            "moderator": ["ADD", "AUTO_APPROVE", "MANAGE_REQUESTS"],
            "admin": ["ADD", "AUTO_APPROVE", "MANAGE_REQUESTS", "MANAGE_LIBRARY", "TRANSCODE", "MANAGE_USERS", "ADMIN"],
        }
        self.assertEqual(set(presets), set(want))
        for name, consts in want.items():
            self.assertEqual(presets[name], consts, name)
            for c in consts:
                self.assertIn(c, py)
        from media_manager import permissions
        self.assertEqual(sum(py[c] for c in want["admin"]), permissions.ALL)


class TestDangerConsistency(unittest.TestCase):
    def test_no_hardcoded_red_inline(self):
        for name in ("admin_users.js", "duplicates.js", "inventory.js"):
            self.assertNotIn("#f87171", _read("js", name), name)
        self.assertNotIn("#f87171", _read("css", "main.css"))

    def test_shared_danger_classes_used(self):
        users = _read("js", "admin_users.js")
        dups = _read("js", "duplicates.js")
        inv = _read("js", "inventory.js")
        self.assertIn("btn-danger-quiet", users)
        self.assertIn("btn-danger-quiet", dups)
        self.assertIn("btn-danger-quiet", inv)
        self.assertIn("btn-danger", dups)

    def test_group_delete_is_quiet_and_still_confirmed(self):
        dups = _read("js", "duplicates.js")
        self.assertRegex(dups, r'class="[^"]*btn-danger-quiet[^"]*" onclick="deleteWorseDuplicates\(\'\$\{g\.id\}\'\)')
        self.assertIn("showConfirmDeleteModal", dups)

    def test_icon_only_buttons_have_aria_label(self):
        users = _read("js", "admin_users.js")
        for tag in re.findall(r"<(?:button|summary)\b[^>]*>\s*[^<\w]{1,4}\s*<", users):
            self.assertIn("aria-label=", tag)


class TestDuplicatesSortUi(unittest.TestCase):
    def test_sort_control_passes_param(self):
        js = _read("js", "duplicates.js")
        self.assertIn('id="dup-sort"', js)
        for v in ("reclaimable", "updated", "title"):
            self.assertIn(f'value="{v}"', js)
        self.assertIn("sort=", js)

    def test_actions_reach_44px_on_phones(self):
        js = _read("js", "duplicates.js")
        css = _read("css", "main.css")
        self.assertIn("dup-action", js)
        self.assertRegex(css, r"\.dup-action \{[^}]*min-height: 44px")


if __name__ == "__main__":
    unittest.main()


class TestAdminPresetFollowsAccountType(unittest.TestCase):
    def setUp(self):
        self.js = _read("js", "admin_users.js")
        self.modal = _edit_modal(self.js)

    def test_role_change_drops_admin_bit_from_submitted_bits(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        utils = _read("js", "utils.js")
        defs = utils[utils.index("window.PERMISSION_DEFS"):utils.index("function renderDiscoveryCard")]
        fn = self.js[self.js.index("function submittedPermissionBits"):]
        fn = fn[:fn.index("\n}\n") + 3]
        script = (
            "const window = {};\n" + defs + "\n" + fn + "\n"
            "const r = (role, preset, bits) => submittedPermissionBits(role, preset, bits);\n"
            "console.log(JSON.stringify([r('user','admin',127), r('admin','admin',127), r('user','trusted',3), r('user','custom',127)]));\n"
        )
        out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        user_admin, admin_admin, trusted, custom = json.loads(out.stdout)
        self.assertEqual(user_admin & 64, 0)
        self.assertEqual(admin_admin & 64, 64)
        self.assertEqual(trusted, 3)
        self.assertEqual(custom & 64, 0)

    def test_role_select_syncs_preset_and_save_sends_role(self):
        self.assertRegex(self.modal, r"roleSel\.onchange")
        self.assertIn("permBody.role = payload.role", self.modal)
        self.assertIn("submittedPermissionBits(", self.modal)


class TestCreateFormLabels(unittest.TestCase):
    def test_create_labels_point_at_cu_ids(self):
        js = _read("js", "admin_users.js")
        start = js.index('id="cu-firstname"') - 1200
        end = js.index("cu-cancel-btn")
        form = js[start:end]
        ids = set(re.findall(r'id="(cu-[^"]+)"', form))
        fors = re.findall(r'<label for="([^"]+)"', form)
        self.assertGreaterEqual(len(fors), 5)
        for f in fors:
            self.assertIn(f, ids, f)
        self.assertFalse([f for f in fors if f.startswith("eu-")])

import unittest

import win11_vm


class WindowsVmTests(unittest.TestCase):
    def test_windows_10_uses_compatible_virtio_drivers(self):
        xml = win11_vm.build_autounattend_xml("amd64", "amd64", "10")

        self.assertIn(r"D:\vioscsi\w10\amd64", xml)
        self.assertIn(r"E:\NetKVM\w10\amd64", xml)
        self.assertNotIn("BypassTPMCheck", xml)

    def test_windows_11_keeps_compatibility_checks(self):
        xml = win11_vm.build_autounattend_xml("amd64", "amd64", "11")

        self.assertIn(r"D:\vioscsi\w11\amd64", xml)
        self.assertIn("BypassTPMCheck", xml)
        self.assertIn("BypassSecureBootCheck", xml)

    def test_windows_profiles_select_osinfo(self):
        self.assertEqual(win11_vm.WINDOWS_VERSIONS["10"]["osinfo"], "win10")
        self.assertEqual(win11_vm.WINDOWS_VERSIONS["11"]["osinfo"], "win11")

    def test_windows_version_must_be_supported(self):
        with self.assertRaisesRegex(ValueError, "Unsupported Windows version"):
            win11_vm.build_autounattend_xml("amd64", "amd64", "8")


if __name__ == "__main__":
    unittest.main()

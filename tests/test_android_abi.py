import io
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from android_abi import (
    ErofsImagePatcher,
    Ext4ImagePatcher,
    PatchRequest,
    detect_erofs_mount_point,
    finalize_staged_system_tree,
    format_abi_manifest_section,
    inject_native_bridge,
    inspect_android_root,
    inspect_android_source,
    patcher_for_image,
    preflight_android_abi,
    prepare_erofs_file_contexts,
    validate_bridge_bundle,
)
from android_image import SPARSE_MAGIC


def write_bridge_bundle(root: Path, name: str = "libndk_translation.so") -> Path:
    (root / "lib64").mkdir(parents=True)
    (root / "lib").mkdir(parents=True)
    (root / "lib64" / name).write_bytes(b"\x7fELF64")
    (root / "lib" / name).write_bytes(b"\x7fELF32")
    (root / "etc" / "binfmt_misc").mkdir(parents=True)
    (root / "etc" / "binfmt_misc" / "arm64_exe").write_text(":arm64_exe:M::...", encoding="utf-8")
    return root


class AndroidAbiTests(unittest.TestCase):
    def test_inspect_root_warns_when_x86_lacks_arm_bridge(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            system = root / "system"
            system.mkdir()
            (system / "build.prop").write_text("ro.product.cpu.abilist=x86_64,x86\n", encoding="utf-8")

            report = inspect_android_root(root, "x86_64")

        self.assertFalse(report.supports_cross_arch)
        self.assertIn("arm64-v8a", " ".join(report.warnings))

    def test_inspect_root_detects_present_bridge(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            system = root / "system"
            system.mkdir()
            (system / "build.prop").write_text(
                "ro.product.cpu.abilist=x86_64,x86,arm64-v8a,armeabi-v7a\n"
                "ro.dalvik.vm.native.bridge=libndk_translation.so\n",
                encoding="utf-8",
            )
            (system / "lib64").mkdir()
            (system / "lib64" / "libndk_translation.so").write_bytes(b"\x7fELF")

            report = inspect_android_root(root, "x86_64")

        self.assertTrue(report.supports_cross_arch)
        self.assertEqual(report.warnings, ())

    def test_inject_native_bridge_copies_libs_and_rewrites_props(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            system = root / "system"
            system.mkdir()
            (system / "build.prop").write_text(
                "ro.product.cpu.abilist=x86_64,x86\nro.product.cpu.abilist64=x86_64\n",
                encoding="utf-8",
            )
            bundle = write_bridge_bundle(root / "bundle")

            report = inject_native_bridge(root, bundle, "x86_64", apply_selinux=False)

            self.assertTrue(report.supports_cross_arch)
            self.assertEqual(report.native_bridge, "libndk_translation.so")
            self.assertTrue((system / "lib64" / "libndk_translation.so").is_file())
            self.assertTrue((system / "etc" / "binfmt_misc" / "arm64_exe").is_file())
            props = (system / "build.prop").read_text(encoding="utf-8")
            self.assertIn("ro.product.cpu.abilist=x86_64,x86,arm64-v8a,armeabi-v7a,armeabi", props)
            self.assertIn("ro.dalvik.vm.native.bridge=libndk_translation.so", props)

    def test_validate_bridge_bundle_rejects_arm64_target(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(ValueError, "only supported on x86_64"):
                validate_bridge_bundle(Path(temp_dir), "aarch64")

    def test_validate_bridge_bundle_requires_library(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            bundle = Path(temp_dir)
            (bundle / "lib64").mkdir()
            with self.assertRaisesRegex(ValueError, "No libndk_translation.so"):
                validate_bridge_bundle(bundle, "x86_64")

    def test_inspect_android_source_directory_with_images_subdir(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            images = Path(temp_dir) / "IMAGES" / "system"
            images.mkdir(parents=True)
            (images / "build.prop").write_text(
                "ro.product.cpu.abilist=x86_64,x86,arm64-v8a\nro.dalvik.vm.native.bridge=libhoudini.so\n",
                encoding="utf-8",
            )
            (images / "lib64").mkdir()
            (images / "lib64" / "libhoudini.so").write_bytes(b"\x7fELF")

            report = inspect_android_source(Path(temp_dir), "x86_64")

        self.assertTrue(report.supports_cross_arch)

    def test_inspect_android_source_zip_archive(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            archive = Path(temp_dir) / "lineage.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("system/build.prop", "ro.product.cpu.abilist=x86_64,x86,arm64-v8a\n")
                zf.writestr("system/lib64/libndk_translation.so", b"\x7fELF")
                zf.writestr("system/build.prop", "ro.dalvik.vm.native.bridge=libndk_translation.so\n")

            report = inspect_android_source(archive, "amd64")

        self.assertTrue(report.bridge_lib_present)
        self.assertIn("arm64-v8a", report.abilist)

    def test_inspect_android_source_warns_when_bridge_missing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            archive = Path(temp_dir) / "broken.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr(
                    "system/build.prop",
                    "ro.product.cpu.abilist=x86_64,x86,arm64-v8a\nro.dalvik.vm.native.bridge=libndk_translation.so\n",
                )

            report = inspect_android_source(archive, "x86_64")

        self.assertFalse(report.supports_cross_arch)
        self.assertIn("not found in archive tree", " ".join(report.warnings))

    def test_inspect_android_source_tar_archive(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            archive = Path(temp_dir) / "aosp.tar.gz"
            payload = b"ro.product.cpu.abilist=arm64-v8a,armeabi-v7a\n"
            with tarfile.open(archive, "w:gz") as tf:
                info = tarfile.TarInfo("./system/build.prop")
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))

            report = inspect_android_source(archive, "aarch64")

        self.assertIn("arm64-v8a", report.abilist)
        self.assertIn("lacks x86 translation", " ".join(report.warnings))

    def test_inspect_android_source_packed_image_falls_back(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            payload = Path(temp_dir) / "payload.bin"
            payload.write_bytes(b"CrAU\x00\x00\x00\x02dummy")

            report = inspect_android_source(payload, "x86_64")

        self.assertEqual(report.abilist, ())
        self.assertIn("inside packed .img/payload.bin", " ".join(report.warnings))

    def test_inspect_android_source_missing_path_raises(self):
        with self.assertRaisesRegex(FileNotFoundError, "Android source not found"):
            inspect_android_source(Path("/nonexistent/source.zip"), "x86_64")

    def test_preflight_strict_abi_rejects_missing_translation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            system = root / "system"
            system.mkdir()
            (system / "build.prop").write_text("ro.product.cpu.abilist=x86_64,x86\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "Strict ABI check failed"):
                preflight_android_abi(root, "x86_64", strict_abi=True)

    def test_finalize_staged_system_tree_inspects_without_bridge(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "build.prop").write_text("ro.product.cpu.abilist=arm64-v8a\n", encoding="utf-8")

            report = finalize_staged_system_tree(root, "aarch64")

        self.assertEqual(report.abilist, ("arm64-v8a",))

    def test_erofs_mount_point_detection(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self.assertEqual(detect_erofs_mount_point(root), "/system")
            (root / "system").mkdir()
            (root / "system" / "build.prop").write_text("x=y\n", encoding="utf-8")
            self.assertEqual(detect_erofs_mount_point(root), "/")

    def test_prepare_erofs_file_contexts_merges_extra_roots(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            selinux = root / "system" / "etc" / "selinux"
            selinux.mkdir(parents=True)
            (selinux / "plat_file_contexts").write_text("/system/lib64(/.*)? u:object_r:system_lib_file:s0\n")
            product = root / "product" / "etc" / "selinux"
            product.mkdir(parents=True)
            (product / "product_file_contexts").write_text("/product(/.*)? u:object_r:system_file:s0\n")

            output = prepare_erofs_file_contexts(root, root / "merged", extra_roots=(root / "product",))

            content = output.read_text(encoding="utf-8")
            self.assertIn("/system/lib64", content)
            self.assertIn("/product", content)
            self.assertIn("libndk_translation", content)

    def test_prepare_erofs_file_contexts_returns_none_without_plat_contexts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            self.assertIsNone(prepare_erofs_file_contexts(Path(temp_dir), Path(temp_dir) / "merged"))

    def test_ext4_patcher_sequence_and_report(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            image = root / "system.img"
            image.write_bytes(b"\0" * 4096)
            bundle = write_bridge_bundle(root / "bundle")
            commands: list[list[str]] = []

            def fake_run(command):
                commands.append(list(command))
                if command[0] == "mount":
                    mount_root = Path(command[-1])
                    (mount_root / "build.prop").write_text("ro.product.cpu.abilist=x86_64,x86\n", encoding="utf-8")

            with patch("android_abi.shutil.which", return_value="/usr/bin/tool"):
                report = Ext4ImagePatcher().patch(
                    PatchRequest(image=image, work_dir=root / "work", bridge_dir=bundle, target_arch="x86_64"),
                    fake_run,
                )

        names = [command[0] for command in commands]
        self.assertEqual(names, ["e2fsck", "resize2fs", "mount", "umount", "resize2fs"])
        self.assertEqual(commands[1][-1], "+128M")
        self.assertEqual(commands[-1][1], "-M")
        self.assertTrue(report.supports_cross_arch)

    def test_erofs_patcher_sequence_and_report(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            image = root / "system.img"
            image.write_bytes(b"\0" * 4096)
            bundle = write_bridge_bundle(root / "bundle")
            commands: list[list[str]] = []

            def fake_run(command):
                commands.append(list(command))
                if command[0] == "fsck.erofs":
                    extracted = Path(command[1].split("=", 1)[1])
                    (extracted / "build.prop").write_text("ro.product.cpu.abilist=x86_64,x86\n", encoding="utf-8")

            with patch("android_abi.shutil.which", return_value="/usr/bin/tool"):
                report = ErofsImagePatcher().patch(
                    PatchRequest(image=image, work_dir=root / "work", bridge_dir=bundle, target_arch="x86_64"),
                    fake_run,
                )

        self.assertEqual(commands[0][0], "fsck.erofs")
        self.assertEqual(commands[-1][0], "mkfs.erofs")
        self.assertIn("-zlz4hc", commands[-1])
        self.assertIn("--mount-point=/system", commands[-1])
        self.assertTrue(report.supports_cross_arch)

    def test_patcher_factory_rejects_sparse_and_unknown(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sparse = root / "sparse.img"
            sparse.write_bytes(bytes(SPARSE_MAGIC) + bytes(24))
            unknown = root / "unknown.img"
            unknown.write_bytes(b"\0" * 64)

            with self.assertRaisesRegex(ValueError, "Decode sparse images"):
                patcher_for_image(sparse)
            with self.assertRaisesRegex(ValueError, "Unsupported filesystem"):
                patcher_for_image(unknown)

    def test_format_abi_manifest_section_serializes_lists(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "build.prop").write_text(
                "ro.product.cpu.abilist=x86_64,x86\nro.product.cpu.abilist32=x86\n",
                encoding="utf-8",
            )

            section = format_abi_manifest_section(inspect_android_root(root, "x86_64"))

        self.assertEqual(section["abilist"], ["x86_64", "x86"])
        self.assertEqual(section["abilist32"], ["x86"])
        self.assertIsInstance(section["warnings"], list)
        self.assertFalse(section["supports_cross_arch"])


if __name__ == "__main__":
    unittest.main()

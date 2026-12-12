import tempfile
import unittest
from pathlib import Path

from android_image import (
    ALIGNMENT,
    BLOCK_SIZE,
    EROFS_MAGIC,
    EXT_MAGIC,
    SPARSE_MAGIC,
    LogicalPartition,
    RawImageDecoder,
    SparseImageDecoder,
    align_up,
    build_lpmake_command,
    decoder_for,
    detect_image_fs,
    image_expanded_size,
    is_sparse_image,
)


def image_bytes(size: int = 2048) -> bytearray:
    return bytearray(size)


class AndroidImageTests(unittest.TestCase):
    def test_detect_image_fs_signatures(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            sparse = root / "sparse.img"
            sparse.write_bytes(bytes(SPARSE_MAGIC) + bytes(24))
            self.assertEqual(detect_image_fs(sparse), "android_sparse")

            erofs = root / "erofs.img"
            buffer = image_bytes()
            buffer[1024:1028] = EROFS_MAGIC
            erofs.write_bytes(buffer)
            self.assertEqual(detect_image_fs(erofs), "erofs")

            ext4 = root / "ext4.img"
            buffer = image_bytes()
            buffer[1080:1082] = EXT_MAGIC
            ext4.write_bytes(buffer)
            self.assertEqual(detect_image_fs(ext4), "ext4")

            unknown = root / "unknown.img"
            unknown.write_bytes(image_bytes())
            self.assertEqual(detect_image_fs(unknown), "unknown")

    def test_detect_image_fs_rejects_missing_file(self):
        with self.assertRaisesRegex(FileNotFoundError, "Partition image not found"):
            detect_image_fs(Path("/nonexistent/image.img"))

    def test_expanded_size_expands_sparse_headers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            sparse = Path(temp_dir) / "super.img"
            header = bytearray(28)
            header[0:4] = SPARSE_MAGIC
            header[12:16] = (4096).to_bytes(4, "little")
            header[16:20] = (64).to_bytes(4, "little")
            sparse.write_bytes(header)

            self.assertEqual(image_expanded_size(sparse), 4096 * 64)
            self.assertTrue(is_sparse_image(sparse))

    def test_expanded_size_of_raw_image_uses_file_size(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            raw = Path(temp_dir) / "system.img"
            raw.write_bytes(b"RAW_PAYLOAD")
            self.assertEqual(image_expanded_size(raw), len(b"RAW_PAYLOAD"))

    def test_empty_raw_image_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            empty = Path(temp_dir) / "empty.img"
            empty.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "Truncated Android super image"):
                image_expanded_size(empty)

    def test_decoder_factory_selects_strategy(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            sparse = Path(temp_dir) / "sparse.img"
            sparse.write_bytes(bytes(SPARSE_MAGIC) + bytes(24))
            raw = Path(temp_dir) / "raw.img"
            raw.write_bytes(b"RAW")

            self.assertIsInstance(decoder_for(sparse), SparseImageDecoder)
            self.assertIsInstance(decoder_for(raw), RawImageDecoder)
            self.assertEqual(decoder_for(raw).decode(raw, Path(temp_dir)), raw)

    def test_align_up(self):
        self.assertEqual(align_up(0), 0)
        self.assertEqual(align_up(1), ALIGNMENT)
        self.assertEqual(align_up(ALIGNMENT), ALIGNMENT)
        self.assertEqual(align_up(ALIGNMENT + 1), ALIGNMENT * 2)
        self.assertEqual(align_up(5000, BLOCK_SIZE), 8192)

    def test_build_lpmake_command_aligns_groups_and_partitions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            system = root / "system.img"
            system.write_bytes(b"\0" * 5000)
            vendor = root / "vendor.img"
            vendor.write_bytes(b"\0" * BLOCK_SIZE)

            command = build_lpmake_command(
                [
                    LogicalPartition("system", "main", system),
                    LogicalPartition("vendor", "main", vendor, readonly=False),
                ],
                root / "super.img",
                metadata_slots=3,
                sparse=True,
            )

        self.assertEqual(command[0], "lpmake")
        self.assertEqual(command[command.index("--metadata-slots") + 1], "3")
        self.assertIn("--partition", command)
        self.assertIn(f"system:readonly:{align_up(5000, BLOCK_SIZE)}:main", command)
        self.assertIn(f"vendor:none:{align_up(BLOCK_SIZE, BLOCK_SIZE)}:main", command)
        self.assertIn("--group", command)
        self.assertEqual(command[-1], "--sparse")
        device = command[command.index("--device") + 1]
        device_size = int(device.split(":")[1])
        self.assertEqual(device_size % ALIGNMENT, 0)

    def test_build_lpmake_command_requires_partitions(self):
        with self.assertRaisesRegex(ValueError, "At least one logical partition"):
            build_lpmake_command([], Path("super.img"))


if __name__ == "__main__":
    unittest.main()

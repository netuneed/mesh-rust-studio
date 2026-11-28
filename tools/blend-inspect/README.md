# blend-inspect

Read the local scenes and storage sizes from a Blender file before opening it. Supports little-endian Blender 5.0 through 5.3 files using file format 01, uncompressed or Zstandard-compressed.

```shell
cargo build --release --locked --manifest-path tools/blend-inspect/Cargo.toml
blend-inspect --scenes project.blend
blend-inspect project.blend
```

Both commands write UTF-8 JSON to standard output. Errors go to standard error with a nonzero exit status. The active scene is identified by the pointer saved in FileGlobal. Its name is null when no matching local scene is present.

The quick scan stops when the next local ID type follows the scene list. It limits the scan to 512 MiB of decoded data and reports `complete=false` on early return. A file picker can fall back to Blender when quick inspection fails.

The full scan reads through the end block and reports the 12 largest meshes, counts by ID type and the total decoded size. ID sizes include the header and following DATA blocks. These are serialized bytes before compression. The scan does not evaluate modifiers or predict viewport memory.

The launcher uses `blend-inspect --needs-preflight project.blend` as a size check. It exits with code 10 at 4 GiB on disk or 12 GiB of decoded data declared in a Zstandard seek table. Exit code 0 means the file is below the disk threshold and its index is absent or below the decoded threshold. This probe reads at most a 16 MiB table and checks its header, entry count and compressed totals. A malformed index or I/O error returns code 1. This mode writes no JSON.

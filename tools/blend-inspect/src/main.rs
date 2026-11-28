//! Read local scene names or measure serialized IDs without constructing Blender objects.
mod preflight;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::ffi::OsStr;
use std::fs::File;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::path::Path;
use std::process::ExitCode;

const HEADER: u64 = 32;
const TOP: usize = 12;
const SCENE_SCAN_LIMIT: u64 = 512 << 20;
const MAX_SCENES: usize = 65_536;

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn skip(reader: &mut impl BufRead, mut count: u64) -> io::Result<()> {
    while count > 0 {
        let available = reader.fill_buf()?.len() as u64;
        if available == 0 {
            return Err(invalid("Block extends beyond end of file"));
        }
        let consumed = available.min(count);
        reader.consume(consumed as usize);
        count -= consumed;
    }
    Ok(())
}

#[derive(Default)]
struct Report {
    // The two-byte ID code is bounded, and only the top meshes need to retain names.
    types: BTreeMap<[u8; 2], (u64, u64)>,
    meshes: Vec<(u64, String)>,
    scenes: Vec<(u64, String)>,
    active: Option<u64>,
    data_blocks: u64,
}

struct Owner {
    code: [u8; 2],
    name: Option<String>,
    start: u64,
}

impl Report {
    fn close(&mut self, owner: Option<Owner>, offset: u64) {
        if let Some(Owner { code, name, start }) = owner {
            let bytes = offset - start;
            let (count, total) = self.types.entry(code).or_default();
            *count += 1;
            *total += bytes;
            if let Some(mesh) = name {
                self.meshes.push((bytes, mesh));
                self.meshes.sort_unstable_by(|a, b| b.cmp(a));
                self.meshes.truncate(TOP);
            }
        }
    }

    fn json(self, version: u16, complete: bool, bytes: u64) -> Value {
        let active = self
            .scenes
            .iter()
            .find(|(ptr, _)| Some(*ptr) == self.active);
        let mut value = json!({
            "version": version, "complete": complete,
            "active_scene": active.map(|(_, name)| name),
            "scenes": self.scenes.iter().map(|(_, name)| name).collect::<Vec<_>>(),
        });
        if complete {
            let mut types = serde_json::Map::new();
            for (code, (count, size)) in self.types {
                types.insert(
                    String::from_utf8_lossy(&code).into_owned(),
                    json!({"count": count, "bytes": size}),
                );
            }
            value["uncompressed_bytes"] = bytes.into();
            value["data_blocks"] = self.data_blocks.into();
            value["id_types"] = types.into();
            value["largest_meshes"] = self
                .meshes
                .into_iter()
                .map(|(size, name)| json!({"name": name, "bytes": size}))
                .collect();
        }
        value
    }
}

fn name(reader: &mut impl Read, code: [u8; 2], size: u64) -> io::Result<(String, u64)> {
    // File format 01, Blender 5.x: ID.name follows five 64-bit pointers.
    let mut prefix = [0u8; 40 + 258];
    let take = size.min(prefix.len() as u64) as usize;
    reader.read_exact(&mut prefix[..take])?;
    let id = prefix
        .get(40..take)
        .ok_or_else(|| invalid("Short ID block"))?;
    if !id.starts_with(&code) {
        return Err(invalid("Unsupported ID name layout"));
    }
    let end = id[2..]
        .iter()
        .position(|b| *b == 0)
        .ok_or_else(|| invalid("Unterminated ID name"))?;
    let name = &id[2..2 + end];
    Ok((String::from_utf8_lossy(name).into_owned(), take as u64))
}

fn inspect(mut reader: impl BufRead, scenes_only: bool) -> io::Result<Value> {
    let mut file_header = [0u8; 17];
    reader.read_exact(&mut file_header)?;
    if &file_header[..13] != b"BLENDER17-01v" {
        return Err(invalid("Expected little-endian Blender 5.x file format 01"));
    }
    let digits = &file_header[13..];
    if !digits.iter().all(u8::is_ascii_digit) {
        return Err(invalid("Invalid Blender version"));
    }
    let version = digits
        .iter()
        .fold(0u16, |n, d| n * 10 + u16::from(d - b'0'));
    if !(500..=503).contains(&version) {
        return Err(invalid(
            "Unsupported Blender version (expected 5.0 through 5.3)",
        ));
    }

    let mut result = Report::default();
    let mut owner = None;
    let mut has_dna = false;
    let mut offset = file_header.len() as u64;
    loop {
        let mut head = [0u8; HEADER as usize];
        reader.read_exact(&mut head)?;
        let (code, rest) = head
            .split_first_chunk::<4>()
            .ok_or_else(|| invalid("Short header"))?;
        let mut address = [0u8; 8];
        address.copy_from_slice(&rest[4..12]);
        let address = u64::from_le_bytes(address);
        let mut size = [0u8; 8];
        size.copy_from_slice(&rest[12..20]);
        let size = u64::from_le_bytes(size);
        if size > i64::MAX as u64 || head[31] & 128 != 0 {
            return Err(invalid("Negative block length or element count"));
        }
        let next = offset
            .checked_add(HEADER)
            .and_then(|n| n.checked_add(size))
            .ok_or_else(|| invalid("Block length overflow"))?;
        if code != b"DATA" {
            result.close(owner.take(), offset);
        }
        let mut used = 0;
        match code {
            b"ENDB" => {
                if size != 0 || !reader.fill_buf()?.is_empty() {
                    return Err(invalid("Invalid end block or trailing data"));
                }
                if result.active.is_none() || !has_dna {
                    return Err(invalid("Missing FileGlobal or DNA block"));
                }
                return Ok(result.json(version, true, next));
            }
            b"DATA" => result.data_blocks += 1,
            b"DNA1" => {
                let mut signature = [0u8; 8];
                if has_dna || size < 8 {
                    return Err(invalid("Invalid DNA block"));
                }
                reader.read_exact(&mut signature)?;
                if &signature != b"SDNANAME" {
                    return Err(invalid("Invalid DNA signature"));
                }
                has_dna = true;
                used = 8;
            }
            b"GLOB" => {
                if result.active.is_some() {
                    return Err(invalid("Duplicate FileGlobal block"));
                }
                // FileGlobal.curscene is the pointer immediately after curscreen.
                if size < 32 {
                    return Err(invalid("Short FileGlobal block"));
                }
                let mut prefix = [0u8; 32];
                reader.read_exact(&mut prefix)?;
                let mut scene = [0u8; 8];
                scene.copy_from_slice(&prefix[24..]);
                result.active = Some(u64::from_le_bytes(scene));
                used = 32;
            }
            [a, b, 0, 0] if a.is_ascii_graphic() && b.is_ascii_graphic() => {
                let id = [*a, *b];
                // Blender writes each local ID type contiguously, before linked-library IDs.
                if scenes_only && !result.scenes.is_empty() && &id != b"SC" {
                    return Ok(result.json(version, false, offset));
                }
                let mut mesh = None;
                if &id == b"SC" || (!scenes_only && &id == b"ME") {
                    let (id_name, consumed) = name(&mut reader, id, size)?;
                    used = consumed;
                    if &id == b"SC" {
                        if result.scenes.len() == MAX_SCENES {
                            return Err(invalid("Scene list exceeds inspection limit"));
                        }
                        result.scenes.push((address, id_name));
                    } else {
                        mesh = Some(id_name);
                    }
                }
                owner = Some(Owner {
                    code: id,
                    name: mesh,
                    start: offset,
                });
            }
            _ => {}
        }
        if scenes_only && next > SCENE_SCAN_LIMIT {
            return Err(invalid("Scene catalog exceeds quick inspection limit"));
        }
        skip(&mut reader, size - used)?;
        offset = next;
    }
}

fn run(path: &Path, scenes_only: bool) -> io::Result<Value> {
    let mut input = BufReader::with_capacity(256 << 10, File::open(path)?);
    if input.fill_buf()?.starts_with(&[0x28, 0xb5, 0x2f, 0xfd]) {
        let mut decoder = zstd::stream::read::Decoder::with_buffer(input)?;
        decoder.window_log_max(27)?;
        inspect(BufReader::with_capacity(256 << 10, decoder), scenes_only)
    } else {
        inspect(input, scenes_only)
    }
}

fn main() -> ExitCode {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if let [mode, path] = args.as_slice()
        && mode == OsStr::new("--needs-preflight")
    {
        return match preflight::needed(Path::new(path)) {
            Ok(true) => ExitCode::from(10),
            Ok(false) => ExitCode::SUCCESS,
            Err(error) => {
                eprintln!("Could not inspect storage size: {error}");
                ExitCode::FAILURE
            }
        };
    }
    let (path, scenes_only) = match args.as_slice() {
        [path] => (path, false),
        [mode, path] if mode == OsStr::new("--scenes") => (path, true),
        _ => {
            eprintln!("Usage: blend-inspect [--scenes | --needs-preflight] FILE.blend");
            return ExitCode::from(2);
        }
    };
    match run(Path::new(path), scenes_only).and_then(|value| {
        let mut stdout = io::stdout().lock();
        serde_json::to_writer(&mut stdout, &value)?;
        writeln!(stdout)
    }) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("Could not inspect blend file: {error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn block(code: &[u8; 4], address: u64, data: &[u8]) -> Vec<u8> {
        let mut bytes = code.to_vec();
        bytes.extend_from_slice(&0i32.to_le_bytes());
        bytes.extend_from_slice(&address.to_le_bytes());
        bytes.extend_from_slice(&(data.len() as u64).to_le_bytes());
        bytes.extend_from_slice(&1i64.to_le_bytes());
        bytes.extend_from_slice(data);
        bytes
    }

    fn fixture() -> Vec<u8> {
        let mut bytes = b"BLENDER17-01v0501".to_vec();
        let mut global = [0u8; 32];
        global[24..].copy_from_slice(&7u64.to_le_bytes());
        bytes.extend(block(b"GLOB", 1, &global));
        let mut scene = vec![0; 40];
        scene.extend_from_slice(b"SCPort\0");
        bytes.extend(block(b"SC\0\0", 7, &scene));
        let mut mesh = vec![0; 40];
        mesh.extend_from_slice(b"MEHill\0");
        bytes.extend(block(b"ME\0\0", 2, &mesh));
        bytes.extend(block(b"DATA", 3, &[7; 15]));
        bytes.extend(block(b"DNA1", 4, b"SDNANAME"));
        bytes.extend(block(b"ENDB", 0, &[]));
        bytes
    }

    #[test]
    fn counts_mesh_and_its_data_including_headers() {
        let file = fixture();
        let report = inspect(Cursor::new(&file), false).unwrap();
        assert_eq!(report["id_types"]["ME"]["bytes"], 32 + 47 + 32 + 15);
        assert_eq!(report["uncompressed_bytes"], file.len());
        assert_eq!(report["active_scene"], "Port");
        assert_eq!(report["largest_meshes"][0]["name"], "Hill");
    }

    #[test]
    fn catalog_stops_before_the_mesh_payload() {
        let mut file = fixture();
        let pos = file.windows(4).position(|w| w == b"ME\0\0").unwrap();
        file.truncate(pos + 32);
        let catalog = inspect(Cursor::new(&file), true).unwrap();
        assert_eq!(catalog["scenes"], json!(["Port"]));
        assert_eq!(catalog["complete"], false);
        assert!(inspect(Cursor::new(file), false).is_err());
    }

    #[test]
    fn rejects_truncated_or_overflowing_blocks_and_extra_bytes() {
        let good = fixture();
        for len in [0, 16, 17, 30, 54, good.len() - 1] {
            assert!(inspect(Cursor::new(&good[..len]), false).is_err());
        }
        let mut huge = good.clone();
        huge[17 + 16..17 + 24].copy_from_slice(&u64::MAX.to_le_bytes());
        assert!(inspect(Cursor::new(huge), false).is_err());
        let mut trailing = good;
        trailing.push(1);
        assert!(inspect(Cursor::new(trailing), false).is_err());
    }

    #[test]
    fn reads_concatenated_zstd_frames_split_inside_a_header() {
        let bytes = fixture();
        let mut frames = zstd::encode_all(&bytes[..19], 1).unwrap();
        frames.extend(zstd::encode_all(&bytes[19..], 1).unwrap());
        let decoded = zstd::stream::Decoder::new(&frames[..]).unwrap();
        let report = inspect(BufReader::with_capacity(7, decoded), false).unwrap();
        assert_eq!(report["active_scene"], "Port");
    }

    #[test]
    fn rejects_unsupported_layouts_and_incomplete_structure() {
        let mut old = fixture();
        old[13..].get_mut(..4).unwrap().copy_from_slice(b"0600");
        assert!(inspect(Cursor::new(old), true).is_err());
        let mut empty = b"BLENDER17-01v0501".to_vec();
        empty.extend(block(b"ENDB", 0, &[]));
        assert!(inspect(Cursor::new(empty), false).is_err());
    }
}

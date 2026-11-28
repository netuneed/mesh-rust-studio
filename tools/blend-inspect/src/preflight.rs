use crate::invalid;
use std::fs::File;
use std::io::{self, BufReader, Read, Seek, SeekFrom};
use std::path::Path;

const DISK_LIMIT: u64 = 4 << 30;
const DECODED_LIMIT: u64 = 12 << 30;
const MAX_TABLE: u64 = 16 << 20;

pub(super) fn needed(path: &Path) -> io::Result<bool> {
    let file = File::open(path)?;
    let size = file.metadata()?.len();
    if size >= DISK_LIMIT {
        return Ok(true);
    }
    let total = seekable_size(&mut BufReader::new(file), size)?;
    Ok(total.is_some_and(|n| n >= DECODED_LIMIT))
}

fn word(reader: &mut impl Read) -> io::Result<u32> {
    let mut bytes = [0; 4];
    reader.read_exact(&mut bytes)?;
    Ok(u32::from_le_bytes(bytes))
}

// Zstandard seekable format v0.1. Only the frame index is read.
fn seekable_size(reader: &mut (impl Read + Seek), size: u64) -> io::Result<Option<u64>> {
    if size < 17 || word(reader)? != 0xfd2f_b528 {
        return Ok(None);
    }
    reader.seek(SeekFrom::End(-9))?;
    let count = u64::from(word(reader)?);
    let mut descriptor = [0u8; 1];
    reader.read_exact(&mut descriptor)?;
    if word(reader)? != 0x8f92_eab1 {
        return Ok(None);
    }
    if descriptor[0] & 0x7c != 0 {
        return Err(invalid("Reserved seek table flags"));
    }
    let checksums = descriptor[0] & 0x80 != 0;
    let table_size = 9 + count * if checksums { 12 } else { 8 };
    if table_size > MAX_TABLE {
        return Err(invalid("Seek table exceeds quick inspection limit"));
    }
    let start = size
        .checked_sub(table_size + 8)
        .ok_or_else(|| invalid("Seek table outside file"))?;
    reader.seek(SeekFrom::Start(start))?;
    if word(reader)? != 0x184d_2a5e || u64::from(word(reader)?) != table_size {
        return Err(invalid("Invalid seek table header"));
    }
    let mut compressed = 0u64;
    let mut decoded = 0u64;
    for _ in 0..count {
        let stored = word(reader)?;
        if stored == 0 {
            return Err(invalid("Empty compressed frame in seek table"));
        }
        compressed += u64::from(stored);
        decoded += u64::from(word(reader)?);
        if checksums {
            word(reader)?;
        }
    }
    if compressed != start {
        return Err(invalid("Seek table frame sizes do not match file"));
    }
    Ok(Some(decoded))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    // Only constructs the index. These tests do not allocate or decode a large frame.
    fn index(stored: u32, descriptor: u8) -> Vec<u8> {
        let mut bytes = 0xfd2f_b528u32.to_le_bytes().to_vec();
        bytes.resize(400, 0);
        bytes.extend(0x184d_2a5eu32.to_le_bytes());
        let entry_size = if descriptor & 128 == 0 { 8 } else { 12 };
        bytes.extend((4u32 * entry_size + 9).to_le_bytes());
        for _ in 0..4 {
            bytes.extend(stored.to_le_bytes());
            bytes.extend((3u32 << 30).to_le_bytes());
            if entry_size == 12 {
                bytes.extend(0u32.to_le_bytes());
            }
        }
        bytes.extend(4u32.to_le_bytes());
        bytes.push(descriptor);
        bytes.extend(0x8f92_eab1u32.to_le_bytes());
        bytes
    }

    fn probe(bytes: &[u8]) -> io::Result<Option<u64>> {
        seekable_size(&mut Cursor::new(bytes), bytes.len() as u64)
    }

    #[test]
    fn sums_frames_at_threshold_with_or_without_checksums() {
        for descriptor in [0, 1, 128, 131] {
            assert_eq!(probe(&index(100, descriptor)).unwrap(), Some(DECODED_LIMIT));
        }
    }

    #[test]
    fn rejects_inconsistent_offsets_flags_and_lengths() {
        assert!(probe(&index(99, 0)).is_err());
        assert!(probe(&index(100, 4)).is_err());
        let mut bad = index(100, 0);
        bad[404] = 1;
        assert!(probe(&bad).is_err());
        let footer = bad.len() - 9;
        bad[footer..footer + 4].copy_from_slice(&u32::MAX.to_le_bytes());
        assert!(probe(&bad).is_err());
    }

    #[test]
    fn accepts_files_without_a_seek_table() {
        let encoded = zstd::encode_all(&b"unindexed project bytes long enough"[..], 1).unwrap();
        assert_eq!(probe(&encoded).unwrap(), None);
    }
}

//! tokens.txt parsing. Format is `token id` per line (UTF-8, tab or space separated).

use std::collections::HashMap;
use std::path::Path;

#[derive(Debug, Clone)]
pub struct Tokens {
    /// Indexed by token id.
    pub list: Vec<String>,
    /// id -> token
    pub map: HashMap<i64, String>,
}

impl Tokens {
    pub fn load(path: &Path) -> anyhow::Result<Self> {
        let raw = std::fs::read_to_string(path)?;
        let lines = raw.lines();
        let mut list: Vec<String> = Vec::new();
        let mut map = HashMap::new();
        for line in lines {
            let line = line.trim_end_matches(['\r']);
            if line.is_empty() {
                continue;
            }
            // Split on the last whitespace run: the id is always the final field.
            let sep = line
                .rfind(char::is_whitespace)
                .ok_or_else(|| anyhow::anyhow!("malformed tokens line: {line:?}"))?;
            let tok = line[..sep].to_string();
            let id: i64 = line[sep + 1..]
                .trim()
                .parse()
                .map_err(|_| anyhow::anyhow!("malformed tokens id in line: {line:?}"))?;
            if id as usize != list.len() {
                anyhow::bail!("tokens ids are not sequential: expected {} got {id}", list.len());
            }
            list.push(tok);
            map.insert(id, tok);
        }
        if list.is_empty() {
            anyhow::bail!("tokens file is empty: {}", path.display());
        }
        Ok(Self { list, map })
    }

    pub fn len(&self) -> usize {
        self.list.len()
    }

    pub fn is_empty(&self) -> bool {
        self.list.is_empty()
    }

    pub fn token(&self, id: i64) -> &str {
        self.map
            .get(&id)
            .map(|s| s.as_str())
            .unwrap_or("!MISSING_TOKEN")
    }
}

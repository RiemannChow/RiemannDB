//! Deterministic, single-writer HNSW over normalized vectors.
//! SQLite remains authoritative for row visibility, filtering and final ranking.

use std::cmp::{Ordering, Reverse};
use std::collections::{BinaryHeap, HashSet};

const M: usize = 20;
const EF_BUILD: usize = 64;

// Node indices are dense. Bound the zero-fill cost on large graphs.
enum Visited {
    Bits(Vec<u64>),
    Sparse(HashSet<usize>),
}

impl Visited {
    fn new(nodes: usize) -> Self {
        if nodes <= 2_000_000 {
            Self::Bits(vec![0; nodes.div_ceil(64)])
        } else {
            Self::Sparse(HashSet::new())
        }
    }

    fn insert(&mut self, i: usize) -> bool {
        match self {
            Self::Sparse(set) => set.insert(i),
            Self::Bits(bits) => {
                let word = &mut bits[i / 64];
                let mask = 1u64 << (i % 64);
                let fresh = *word & mask == 0;
                *word |= mask;
                fresh
            }
        }
    }
}

struct Node {
    id: i64,
    vector: Vec<f32>,
    links: Vec<Vec<usize>>,
}

#[derive(Copy, Clone, Debug)]
struct Hit(f32, usize);

impl PartialEq for Hit {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}
impl Eq for Hit {}
impl PartialOrd for Hit {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl Ord for Hit {
    fn cmp(&self, other: &Self) -> Ordering {
        self.0.total_cmp(&other.0).then(self.1.cmp(&other.1))
    }
}

// Fixed-size slices let LLVM unroll the inner loop without tail checks.
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx")]
fn dot128_avx(a: &[f32; 128], b: &[f32; 128]) -> f32 {
    dot128(a, b)
}

#[inline(always)]
fn dot128(a: &[f32; 128], b: &[f32; 128]) -> f32 {
    let mut sum = [0.0; 8];
    for j in 0..16 {
        for i in 0..8 {
            sum[i] += a[j * 8 + i] * b[j * 8 + i];
        }
    }
    sum.into_iter().sum()
}

// Independent accumulators allow vectorization without requiring CPU-specific flags.
pub(crate) fn dot(a: &[f32], b: &[f32]) -> f32 {
    if let (Ok(a), Ok(b)) = (<&[f32; 128]>::try_from(a), <&[f32; 128]>::try_from(b)) {
        #[cfg(target_arch = "x86_64")]
        if is_x86_feature_detected!("avx") {
            // SAFETY: runtime detection includes OS support for AVX registers.
            return unsafe { dot128_avx(a, b) };
        }
        return dot128(a, b);
    }
    let mut sum = [0.0; 8];
    let (aa, tail_a) = a.as_chunks::<8>();
    let (bb, tail_b) = b.as_chunks::<8>();
    for (x, y) in aa.iter().zip(bb) {
        for i in 0..8 {
            sum[i] += x[i] * y[i];
        }
    }
    let tail = tail_a.iter().zip(tail_b).map(|(x, y)| x * y);
    sum.into_iter().chain(tail).sum()
}

pub struct Graph {
    nodes: Vec<Node>,
    entry: usize,
    rng: u64,
}

impl Graph {
    pub fn new() -> Self {
        Self {
            nodes: Vec::new(),
            entry: 0,
            rng: 0x5249454d414e4e,
        }
    }

    fn level(&mut self) -> usize {
        let mut height = 0;
        while height < 16 {
            self.rng ^= self.rng << 13;
            self.rng ^= self.rng >> 7;
            self.rng ^= self.rng << 17;
            if self.rng > u64::MAX / M as u64 {
                break;
            }
            height += 1;
        }
        height
    }

    fn hit(&self, q: &[f32], i: usize) -> Hit {
        Hit(dot(q, &self.nodes[i].vector), i)
    }

    fn descend(&self, q: &[f32], first_layer: usize) -> usize {
        let mut best = self.hit(q, self.entry);
        for layer in (first_layer..self.nodes[self.entry].links.len()).rev() {
            loop {
                let before = best;
                for &i in &self.nodes[before.1].links[layer] {
                    best = best.max(self.hit(q, i));
                }
                if before == best {
                    break;
                }
            }
        }
        best.1
    }

    fn layer(&self, q: &[f32], entry: usize, layer: usize, ef: usize, sorted: bool) -> Vec<Hit> {
        let seed = self.hit(q, entry);
        let mut seen = Visited::new(self.nodes.len());
        seen.insert(entry);
        let mut frontier = BinaryHeap::from([seed]);
        let mut best = BinaryHeap::from([Reverse(seed)]);
        // Time-ordered trajectories can loop back to their starting point.
        // Seed both endpoints on the base layer to connect across that seam.
        if layer == 0 {
            for i in [0, self.nodes.len() - 1] {
                if seen.insert(i) {
                    let hit = self.hit(q, i);
                    frontier.push(hit);
                    best.push(Reverse(hit));
                    if best.len() > ef {
                        best.pop();
                    }
                }
            }
        }
        while let Some(current) = frontier.pop() {
            if best.len() >= ef && current < best.peek().unwrap().0 {
                break;
            }
            for &neighbor in &self.nodes[current.1].links[layer] {
                if !seen.insert(neighbor) {
                    continue;
                }
                let item = self.hit(q, neighbor);
                if best.len() < ef || item > best.peek().unwrap().0 {
                    frontier.push(item);
                    best.push(Reverse(item));
                    if best.len() > ef {
                        best.pop();
                    }
                }
            }
        }
        (if sorted {
            best.into_sorted_vec()
        } else {
            best.into_vec()
        })
        .into_iter()
        .map(|Reverse(item)| item)
        .collect()
    }

    pub fn insert(&mut self, id: i64, vector: Vec<f32>) {
        let top = self.level();
        let idx = self.nodes.len();
        let mut links = vec![Vec::new(); top + 1];
        if idx > 0 {
            let mut seed = self.descend(&vector, top + 1);
            let common = top.min(self.nodes[self.entry].links.len() - 1);
            for layer in (0..=common).rev() {
                // Preserve construction quality once the working set outgrows a small device.
                let breadth = if idx >= 16384 { 128 } else { EF_BUILD };
                let candidates = self.layer(&vector, seed, layer, breadth, true);
                seed = candidates[0].1;
                // Keep diverse links so clusters retain routes to other regions.
                for candidate in candidates {
                    let v = &self.nodes[candidate.1].vector;
                    if links[layer]
                        .iter()
                        .all(|&i: &usize| dot(v, &self.nodes[i].vector) <= candidate.0)
                    {
                        links[layer].push(candidate.1);
                        if links[layer].len() == M {
                            break;
                        }
                    }
                }
            }
        }
        self.nodes.push(Node { id, vector, links });
        for layer in 0..=top {
            let max_degree = if layer == 0 { 2 * M } else { M };
            for &neighbor in &self.nodes[idx].links[layer].clone() {
                let mut back = std::mem::take(&mut self.nodes[neighbor].links[layer]);
                back.push(idx);
                if back.len() > max_degree {
                    let vector = &self.nodes[neighbor].vector;
                    let farthest = back
                        .iter()
                        .enumerate()
                        .min_by_key(|(_, i)| self.hit(vector, **i))
                        .unwrap()
                        .0;
                    back.swap_remove(farthest);
                }
                self.nodes[neighbor].links[layer] = back;
            }
        }
        if top + 1 > self.nodes[self.entry].links.len() {
            self.entry = idx;
        }
    }

    // Only topology is persisted. IDs and vectors are read from the same SQLite
    // snapshot and bound to these bytes by the cache digest in the SDK.
    pub fn encode(&self, start: usize, count: usize) -> Result<Vec<u8>, &'static str> {
        let end = start.checked_add(count).ok_or("invalid range")?;
        let nodes = self.nodes.get(start..end).ok_or("invalid range")?;
        let mut bytes = Vec::new();
        for node in nodes {
            bytes.push(node.links.len() as u8);
            for layer in &node.links {
                bytes.push(layer.len() as u8);
                for &target in layer {
                    bytes.extend(
                        u32::try_from(target)
                            .map_err(|_| "graph too large")?
                            .to_le_bytes(),
                    );
                }
            }
        }
        Ok(bytes)
    }

    pub fn restore_node(
        &mut self,
        id: i64,
        vector: Vec<f32>,
        bytes: &mut &[u8],
    ) -> Result<(), &'static str> {
        let levels = bytes.split_off_first().ok_or("missing levels")?.to_owned() as usize;
        if !(1..=17).contains(&levels) {
            return Err("invalid levels");
        }
        let mut links = Vec::with_capacity(levels);
        for layer in 0..levels {
            let n = bytes.split_off_first().ok_or("missing degree")?.to_owned() as usize;
            if n > if layer == 0 { 2 * M } else { M } {
                return Err("invalid degree");
            }
            let data = bytes.split_off(..4 * n).ok_or("missing edges")?;
            links.push(
                data.as_chunks::<4>()
                    .0
                    .iter()
                    .map(|&x| u32::from_le_bytes(x) as usize)
                    .collect(),
            );
        }
        let i = self.nodes.len();
        if i == 0 || levels > self.nodes[self.entry].links.len() {
            self.entry = i;
        }
        self.nodes.push(Node { id, vector, links });
        Ok(())
    }

    pub fn validate(&self) -> Result<(), &'static str> {
        for (i, node) in self.nodes.iter().enumerate() {
            for (layer, edges) in node.links.iter().enumerate() {
                for &target in edges {
                    if i == target
                        || !self
                            .nodes
                            .get(target)
                            .is_some_and(|n| n.links.len() > layer)
                    {
                        return Err("invalid neighbor");
                    }
                }
            }
        }
        Ok(())
    }

    pub fn search(&self, q: &[f32], ef: usize) -> Vec<i64> {
        self.shortlist(q, ef, true)
    }

    pub fn shortlist(&self, q: &[f32], ef: usize, sorted: bool) -> Vec<i64> {
        if self.nodes.is_empty() || ef == 0 {
            return Vec::new();
        }
        let start = self.descend(q, 1);
        // Explore more nodes on large high-recall requests without increasing
        // the SQL parameter count or changing the requested shortlist size.
        let breadth = if self.nodes.len() >= 100_000 && (512..=768).contains(&ef) {
            ef * 5
        } else {
            ef
        };
        self.layer(q, start, 0, breadth, sorted || breadth > ef)
            .into_iter()
            .take(ef)
            .map(|h| self.nodes[h.1].id)
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fixed_width_preserves_accumulation_order() {
        let a: Vec<_> = (0..128).map(|i| (i as f32).sin()).collect();
        let b: Vec<_> = (0..128).map(|i| (i as f32).cos()).collect();
        let mut sums = [0_f32; 8];
        for i in 0..128 {
            sums[i % 8] += a[i] * b[i];
        }
        assert_eq!(super::dot(&a, &b), sums.into_iter().sum::<f32>());
    }

    #[test]
    fn visited_handles_word_boundaries() {
        for n in [130, 2_000_001] {
            let mut seen = Visited::new(n);
            for i in [0, 63, 64, n - 1] {
                assert!(seen.insert(i));
                assert!(!seen.insert(i));
            }
        }
    }

    #[test]
    fn finds_neighbors_across_layers() {
        let mut graph = Graph::new();
        assert!(graph.search(&[1., 0.], 10).is_empty());
        for i in 0..512 {
            let a = i as f32 * std::f32::consts::TAU / 512.;
            graph.insert(i, vec![a.cos(), a.sin()]);
        }
        assert!(graph.nodes[graph.entry].links.len() > 1);
        for (i, node) in graph.nodes.iter().enumerate() {
            assert_eq!(graph.search(&node.vector, 32)[0], i as i64);
            for (layer, links) in node.links.iter().enumerate() {
                assert!(links.len() <= if layer == 0 { 2 * M } else { M });
                assert!(links
                    .iter()
                    .all(|&j| graph.nodes[j].links.len() > layer && i != j));
            }
        }
    }

    #[test]
    fn snapshot_roundtrip_and_invalid_edges() {
        let mut a = Graph::new();
        let mut b = Graph::new();
        for i in 0..100 {
            a.insert(i, vec![i as f32 / 100., 0.1]);
        }
        let data = a.encode(0, 100).unwrap();
        let mut bytes = data.as_slice();
        for node in &a.nodes {
            b.restore_node(node.id, node.vector.clone(), &mut bytes)
                .unwrap();
        }
        assert!(bytes.is_empty());
        b.validate().unwrap();
        assert_eq!(a.search(&[1., 0.], 10), b.search(&[1., 0.], 10));
        b.nodes[0].links[0].push(100);
        assert!(b.validate().is_err());
        assert!(b.restore_node(0, vec![], &mut &[1u8, 1, 0][..]).is_err());
    }

    #[test]
    fn equal_scores_are_deterministic() {
        let mut graph = Graph::new();
        for i in 0..80 {
            graph.insert(i, vec![1.0; 9]);
        }
        let q = vec![1.0; 9];
        let hits = graph.search(&q, 8);
        assert_eq!(hits.len(), 8);
        assert_eq!(hits, graph.search(&q, 8));
        assert_eq!(dot(&q, &q), 9.);
    }
}

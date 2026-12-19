//! Deterministic, single-writer HNSW over normalized vectors.
//! SQLite remains authoritative for row visibility, filtering and final ranking.

use std::cmp::{Ordering, Reverse};
use std::collections::{BinaryHeap, HashSet};

const M: usize = 20;
const EF_BUILD: usize = 128;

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

// Independent accumulators allow vectorization without requiring CPU-specific flags.
fn dot(a: &[f32], b: &[f32]) -> f32 {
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

    fn layer(&self, q: &[f32], entry: usize, layer: usize, ef: usize) -> Vec<Hit> {
        let seed = self.hit(q, entry);
        let mut seen = HashSet::from([entry]);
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
        best.into_sorted_vec()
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
                let candidates = self.layer(&vector, seed, layer, EF_BUILD);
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

    pub fn search(&self, q: &[f32], ef: usize) -> Vec<i64> {
        if self.nodes.is_empty() || ef == 0 {
            return Vec::new();
        }
        let start = self.descend(q, 1);
        self.layer(q, start, 0, ef)
            .into_iter()
            .map(|h| self.nodes[h.1].id)
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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

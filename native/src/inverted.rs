//! Optional single-probe inverted file for well-separated, bounded scans.
use crate::{graph::dot, Scan};

struct Cell {
    center: Vec<f32>,
    rows: Vec<usize>,
    start: usize,
}

pub(crate) struct Inverted(Vec<Cell>);

fn nearest(cells: &[Cell], q: &[f32]) -> (usize, f32, f32) {
    let (mut index, mut first, mut second) = (0, -2., -2.);
    for (i, cell) in cells.iter().enumerate() {
        let score = dot(&cell.center, q);
        if score > first {
            (index, first, second) = (i, score, first);
        } else if score > second {
            second = score;
        }
    }
    (index, first, second)
}

impl Inverted {
    pub(crate) fn build(scan: &mut Scan) -> Option<Self> {
        if !(2048..=16384).contains(&scan.rows.len()) || !(64..=512).contains(&scan.dim) {
            return None;
        }
        let mut cells = Vec::new();
        let mut sums: Vec<Vec<f32>> = Vec::new();
        for (i, v) in scan.values.chunks_exact(scan.dim).enumerate() {
            let row = scan.rows[i];
            // Shortlist by cosine only when the strength term is constant.
            if row.2 != scan.rows[0].2 || row.3 != scan.rows[0].3 {
                return None;
            }
            let (j, similarity, _) = nearest(&cells, v);
            let scale = row.4.recip() as f32;
            if similarity * scale < 0.45 {
                if cells.len() == 64 {
                    return None;
                }
                let center: Vec<_> = v.iter().map(|x| x * scale).collect();
                sums.push(center.clone());
                cells.push(Cell {
                    center,
                    start: 0,
                    rows: vec![i],
                });
            } else {
                let cell = &mut cells[j];
                cell.rows.push(i);
                let sum = &mut sums[j];
                for (x, y) in sum.iter_mut().zip(v) {
                    *x += y * scale;
                }
                let inv = dot(sum, sum).sqrt().recip();
                for (x, y) in cell.center.iter_mut().zip(sum) {
                    *x = *y * inv;
                }
            }
        }
        if cells.len() < 2 {
            return None;
        }
        // Verify assignments after centroid drift. Reject ambiguous training data.
        for (j, cell) in cells.iter().enumerate() {
            for &i in &cell.rows {
                let v = &scan.values[i * scan.dim..(i + 1) * scan.dim];
                let (winner, first, second) = nearest(&cells, v);
                if winner != j || first - second < 0.20 * scan.rows[i].4 as f32 {
                    return None;
                }
            }
        }
        // Group vectors in place. Keep metadata in ID order for binary searches.
        let n = scan.rows.len();
        let mut order: Vec<_> = (0..n).collect();
        scan.offsets = order.clone();
        let mut dest = 0;
        for cell in &mut cells {
            cell.start = dest * scan.dim;
            for &i in &cell.rows {
                let source = scan.offsets[i];
                if source != dest {
                    let (left, right) = scan.values.split_at_mut(source * scan.dim);
                    left[dest * scan.dim..(dest + 1) * scan.dim]
                        .swap_with_slice(&mut right[..scan.dim]);
                    scan.offsets.swap(i, order[dest]);
                    order.swap(dest, source);
                }
                dest += 1;
            }
        }
        Some(Self(cells))
    }

    pub(crate) fn probe(&self, scan: &Scan, q: &[f32], k: usize, ef: usize) -> Option<Vec<i64>> {
        let (j, best, second) = nearest(&self.0, q);
        let rows = &self.0[j].rows;
        if best < 0.65 || best - second < 0.35 || rows.len() < ef || rows.len() > 1024 {
            return None;
        }
        let mut hits: Vec<_> = scan.values[self.0[j].start..]
            .chunks_exact(scan.dim)
            .zip(rows)
            .map(|(v, &i)| (dot(q, v) / scan.rows[i].4 as f32, i))
            .collect();
        // Include near ties in the double-precision rerank.
        let keep = (k + 4).min(ef);
        let (_, nth, _) = hits.select_nth_unstable_by(keep - 1, |a, b| b.0.total_cmp(&a.0));
        let floor = nth.0 - 1e-5;
        if floor < 0.5 {
            return None;
        }
        Some(
            hits.into_iter()
                .filter(|h| h.0 >= floor)
                .map(|h| scan.rows[h.1].0)
                .collect(),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Scan {
        let mut data = Scan {
            cells: None,
            offsets: Vec::new(),
            dim: 64,
            values: vec![0.; 2048 * 64],
            rows: Vec::new(),
        };
        for i in 0..2048 {
            data.values[i * 64 + i % 4] = 1.;
            data.rows.push((i as i64, 1., 1., 1., 1.));
        }
        data
    }

    #[test]
    fn clustered_layout_preserves_exact_ranking_and_ties() {
        let mut data = fixture();
        let mut q = vec![0.; 64];
        q[2] = 1.;
        let expected = data.rank_rows(&q, 1., 1., 10, None);
        let cells = Inverted::build(&mut data).unwrap();
        assert_eq!(expected, data.rank_rows(&q, 1., 1., 10, None));
        let mut query: Vec<_> = q.iter().map(|&x| x as f32).collect();
        let ids = cells.probe(&data, &query, 10, 128).unwrap();
        assert_eq!(ids.len(), 512);
        assert_eq!(expected, data.rank_rows(&q, 1., 1., 10, Some((ids, 2047))));
        query[2] = 0.707;
        query[1] = 0.707;
        assert!(cells.probe(&data, &query, 10, 128).is_none());
    }

    #[test]
    fn mixed_strength_disables_routing() {
        let mut data = fixture();
        data.rows[10].2 = 0.5;
        assert!(Inverted::build(&mut data).is_none());
        assert!(data.offsets.is_empty());
    }
}

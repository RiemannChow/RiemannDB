//! Optional acceleration only. No SQLite access and no native persistent state.
mod graph;
mod inverted;

use graph::Graph;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

fn dimensions(dim: usize) -> PyResult<()> {
    if !(1..=16384).contains(&dim) {
        return Err(PyValueError::new_err("expected 1..16384 dimensions"));
    }
    Ok(())
}

fn decode(blob: &[u8], dim: usize, mut visit: impl FnMut(usize, f64)) -> Result<(), &'static str> {
    if blob.len() == dim {
        for (i, &b) in blob.iter().enumerate() {
            visit(i, b as i8 as f64);
        }
    } else if blob.len() == 4 * dim {
        for (i, b) in blob.as_chunks::<4>().0.iter().enumerate() {
            visit(i, f32::from_le_bytes(*b) as f64);
        }
    } else {
        return Err("invalid vector length");
    }
    Ok(())
}

fn unit(mut vector: Vec<f32>) -> Result<Vec<f32>, &'static str> {
    let norm = vector
        .iter()
        .map(|&x| f64::from(x).powi(2))
        .sum::<f64>()
        .sqrt();
    if !norm.is_finite() || norm == 0. {
        return Err("invalid vector norm");
    }
    for x in &mut vector {
        *x = (f64::from(*x) / norm) as f32;
    }
    Ok(vector)
}

fn score(query: &[f64], blob: &[u8]) -> Result<f64, &'static str> {
    let (mut dot, mut norm) = (0., 0.);
    decode(blob, query.len(), |i, x| {
        dot += query[i] * x;
        norm += x * x;
    })?;
    if !norm.is_finite() || norm == 0. {
        return Err("invalid vector norm");
    }
    Ok((dot / norm.sqrt()).clamp(-1., 1.))
}

/// Batch-score encoded vectors against a normalized query from the Python SDK.
#[pyfunction]
fn cosines(py: Python<'_>, query: Vec<f64>, rows: Vec<Bound<'_, PyBytes>>) -> PyResult<Vec<f64>> {
    dimensions(query.len())?;
    let blobs: Vec<_> = rows.iter().map(|b| b.as_bytes()).collect();
    py.detach(|| {
        blobs
            .iter()
            .map(|blob| score(&query, blob))
            .collect::<Result<_, _>>()
    })
    .map_err(PyValueError::new_err)
}

type InputRow<'py> = (i64, f64, f64, f64, Bound<'py, PyBytes>);
type RankedRow = (f64, f64, i64, f64);

/// Keep only each batch's top k before crossing back into Python.
#[pyfunction]
fn rank_batch(
    py: Python<'_>,
    query: Vec<f64>,
    rows: Vec<InputRow<'_>>,
    now: f64,
    half_life: f64,
    k: usize,
) -> PyResult<Vec<RankedRow>> {
    dimensions(query.len())?;
    let items: Vec<_> = rows
        .iter()
        .map(|(id, t, b, u, v)| (*id, *t, *b, *u, v.as_bytes()))
        .collect();
    py.detach(|| {
        let mut ranked = Vec::with_capacity(items.len());
        for (id, observed, base, touched, blob) in items {
            let sim = score(&query, blob)?;
            let strength = base * (-(now - touched).max(0.0) / half_life).exp2();
            let rank = 0.8 * (sim + 1.0) / 2.0 + 0.2 * strength;
            ranked.push((rank, observed, id, sim));
        }
        if k < ranked.len() {
            ranked.select_nth_unstable_by(k, |a, b| {
                b.partial_cmp(a).unwrap_or(std::cmp::Ordering::Equal)
            });
            ranked.truncate(k);
        }
        Ok::<_, &'static str>(ranked)
    })
    .map_err(PyValueError::new_err)
}

#[pyclass]
struct Hnsw {
    dim: usize,
    index: Graph,
    loading: bool,
}

#[pymethods]
impl Hnsw {
    #[new]
    fn new(dim: usize) -> PyResult<Self> {
        dimensions(dim)?;
        Ok(Self {
            dim,
            index: Graph::new(),
            loading: false,
        })
    }

    fn extend(&mut self, py: Python<'_>, rows: Vec<(i64, Bound<'_, PyBytes>)>) -> PyResult<()> {
        if self.loading {
            return Err(PyValueError::new_err("incomplete snapshot"));
        }
        let blobs: Vec<_> = rows.iter().map(|(id, b)| (*id, b.as_bytes())).collect();
        py.detach(|| {
            for (id, blob) in blobs {
                let mut v = Vec::with_capacity(self.dim);
                decode(blob, self.dim, |_, v_i| v.push(v_i as f32))?;
                self.index.insert(id, unit(v)?);
            }
            Ok::<(), &'static str>(())
        })
        .map_err(PyValueError::new_err)
    }

    fn links(&self, start: usize, count: usize) -> PyResult<Vec<u8>> {
        self.index
            .encode(start, count)
            .map_err(PyValueError::new_err)
    }

    fn restore_chunk(
        &mut self,
        py: Python<'_>,
        rows: Vec<(i64, Bound<'_, PyBytes>)>,
        data: &[u8],
    ) -> PyResult<()> {
        self.loading = true;
        let blobs: Vec<_> = rows.iter().map(|(id, b)| (*id, b.as_bytes())).collect();
        py.detach(|| {
            let mut bytes = data;
            for (id, blob) in blobs {
                let mut vector = Vec::with_capacity(self.dim);
                decode(blob, self.dim, |_, x| vector.push(x as f32))?;
                self.index.restore_node(id, unit(vector)?, &mut bytes)?;
            }
            if !bytes.is_empty() {
                return Err("extra snapshot data");
            }
            Ok(())
        })
        .map_err(PyValueError::new_err)
    }

    fn finish_restore(&mut self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| self.index.validate())
            .map_err(PyValueError::new_err)?;
        self.loading = false;
        Ok(())
    }

    fn candidates(&self, py: Python<'_>, query: Vec<f32>, ef: usize) -> PyResult<Vec<i64>> {
        if self.loading {
            return Err(PyValueError::new_err("incomplete snapshot"));
        }
        if query.len() != self.dim {
            return Err(PyValueError::new_err("wrong dimension"));
        }
        let q = unit(query).map_err(PyValueError::new_err)?;
        Ok(py.detach(|| self.index.search(&q, ef)))
    }
}

/// Normalize a batch using the same hypot denominators as the Python codec.
#[pyfunction]
fn pack_batch<'py>(
    py: Python<'py>,
    rows: Vec<Vec<f64>>,
    norms: Vec<f64>,
) -> PyResult<Vec<Bound<'py, PyBytes>>> {
    if rows.len() != norms.len() {
        return Err(PyValueError::new_err("batch length mismatch"));
    }
    rows.iter()
        .zip(norms)
        .map(|(v, n)| {
            dimensions(v.len())?;
            if !n.is_finite() || n <= 0. {
                return Err(PyValueError::new_err("invalid norm"));
            }
            PyBytes::new_with(py, 4 * v.len(), |out| {
                for (slot, x) in out.as_chunks_mut::<4>().0.iter_mut().zip(v) {
                    slot.copy_from_slice(&((*x / n) as f32).to_le_bytes());
                }
                Ok(())
            })
        })
        .collect()
}

/// Immutable scan buffer for bounded, read-mostly spaces.
#[pyclass]
struct Scan {
    cells: Option<inverted::Inverted>,
    offsets: Vec<usize>,
    dim: usize,
    values: Vec<f32>,
    rows: Vec<(i64, f64, f64, f64, f64)>,
}

#[pymethods]
impl Scan {
    #[new]
    #[pyo3(signature = (dim, rows, clustered=false))]
    fn new(py: Python<'_>, dim: usize, rows: Vec<InputRow<'_>>, clustered: bool) -> PyResult<Self> {
        dimensions(dim)?;
        let mut data = Self {
            cells: None,
            offsets: Vec::new(),
            dim,
            values: Vec::with_capacity(rows.len() * dim),
            rows: Vec::with_capacity(rows.len()),
        };
        for (id, t, b, u, blob) in rows {
            let mut norm = 0.;
            decode(blob.as_bytes(), dim, |_, x| {
                norm += x * x;
                data.values.push(x as f32);
            })
            .map_err(PyValueError::new_err)?;
            if !norm.is_finite() || norm == 0. {
                return Err(PyValueError::new_err("invalid norm"));
            }
            data.rows.push((id, t, b, u, norm.sqrt()));
        }
        if clustered {
            data.cells = py.detach(|| inverted::Inverted::build(&mut data));
        }
        Ok(data)
    }

    #[pyo3(signature = (query, now, half_life, k, shortlist=None))]
    fn rank(
        &self,
        py: Python<'_>,
        query: Vec<f64>,
        now: f64,
        half_life: f64,
        k: usize,
        shortlist: Option<(Vec<i64>, i64)>,
    ) -> PyResult<Vec<RankedRow>> {
        if query.len() != self.dim {
            return Err(PyValueError::new_err("wrong dimension"));
        }
        Ok(py.detach(|| self.rank_rows(&query, now, half_life, k, shortlist)))
    }

    // Keep graph candidates and scored tuples on the Rust side.
    #[allow(clippy::too_many_arguments)]
    fn ann_ids(
        &self,
        py: Python<'_>,
        graph: &Hnsw,
        query: Vec<f64>,
        norm: f64,
        now: f64,
        half_life: f64,
        k: usize,
        ef: usize,
        cutoff: i64,
    ) -> PyResult<Vec<i64>> {
        Ok(self
            .ann_rank(py, graph, query, norm, now, half_life, k, ef, cutoff)?
            .into_iter()
            .map(|row| row.2)
            .collect())
    }

    #[allow(clippy::too_many_arguments)]
    fn ann_rank(
        &self,
        py: Python<'_>,
        graph: &Hnsw,
        mut query: Vec<f64>,
        norm: f64,
        now: f64,
        half_life: f64,
        k: usize,
        ef: usize,
        cutoff: i64,
    ) -> PyResult<Vec<RankedRow>> {
        if graph.loading
            || graph.dim != self.dim
            || query.len() != self.dim
            || !norm.is_finite()
            || norm <= 0.
            || !(1..=768).contains(&ef)
            || k == 0
            || k > ef
        {
            return Err(PyValueError::new_err("invalid ANN arguments"));
        }
        for x in &mut query {
            *x /= norm;
        }
        let q = unit(query.iter().map(|&x| x as f32).collect()).map_err(PyValueError::new_err)?;
        Ok(py.detach(|| {
            let ids = self
                .rows
                .last()
                .filter(|r| r.0 <= cutoff)
                .and(self.cells.as_ref())
                .and_then(|cells| cells.probe(self, &q, k, ef))
                .unwrap_or_else(|| graph.index.shortlist(&q, ef, false));
            self.rank_rows(&query, now, half_life, k, Some((ids, cutoff)))
        }))
    }
}

impl Scan {
    fn rank_rows(
        &self,
        query: &[f64],
        now: f64,
        half_life: f64,
        k: usize,
        shortlist: Option<(Vec<i64>, i64)>,
    ) -> Vec<RankedRow> {
        let mut indexes = Vec::new();
        if let Some((ids, cutoff)) = shortlist {
            indexes.reserve(ids.len());
            let first = self.rows.first().map_or(0, |r| r.0);
            for id in ids {
                // Dense IDs are common after bulk ingestion. Check gaps before
                // falling back to binary search for deleted or filtered rows.
                let offset = id.wrapping_sub(first) as usize;
                if self.rows.get(offset).is_some_and(|row| row.0 == id) {
                    indexes.push(offset);
                } else if let Ok(i) = self.rows.binary_search_by_key(&id, |r| r.0) {
                    indexes.push(i);
                }
            }
            indexes.extend(self.rows.partition_point(|r| r.0 <= cutoff)..self.rows.len());
        }
        if indexes.len() < k {
            indexes.clear();
            indexes.extend(0..self.rows.len());
        }
        let mut best: Vec<_> = indexes
            .into_iter()
            .map(|i| {
                let (id, t, b, u, norm) = self.rows[i];
                let offset = self.offsets.get(i).copied().unwrap_or(i) * self.dim;
                let v = &self.values[offset..offset + self.dim];
                let dot = query
                    .iter()
                    .zip(v)
                    .fold(0., |s, (q, x)| s + q * f64::from(*x));
                let sim = (dot / norm).clamp(-1., 1.);
                let strength = b * (-(now - u).max(0.) / half_life).exp2();
                (0.8 * (sim + 1.) / 2. + 0.2 * strength, t, id, sim)
            })
            .collect();
        let cmp =
            |a: &RankedRow, b: &RankedRow| b.partial_cmp(a).unwrap_or(std::cmp::Ordering::Equal);
        if k < best.len() {
            best.select_nth_unstable_by(k, cmp);
            best.truncate(k);
        }
        best.sort_unstable_by(cmp);
        best
    }
}

#[pymodule]
fn riemanndb_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    m.add("SCAN_SHORTLIST", true)?;
    m.add_class::<Scan>()?;
    m.add_class::<Hnsw>()?;
    m.add_function(wrap_pyfunction!(pack_batch, m)?)?;
    m.add_function(wrap_pyfunction!(rank_batch, m)?)?;
    m.add_function(wrap_pyfunction!(cosines, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn accepts_both_encodings_and_rejects_bad_storage() {
        let q = [1., 0.];
        assert_eq!(score(&q, &[129, 0]), Ok(-1.));
        let encoded: Vec<u8> = [3f32, 4f32].iter().flat_map(|x| x.to_le_bytes()).collect();
        assert_eq!(score(&q, &encoded), Ok(0.6));
        assert!(score(&q, &[1]).is_err());
        assert!(score(&q, &[0, 0]).is_err());
        assert!(unit(vec![f32::NAN]).is_err());
    }
}

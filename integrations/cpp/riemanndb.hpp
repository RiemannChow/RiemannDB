#pragma once
#include <pybind11/embed.h>
#include <pybind11/stl.h>
#include <string>
#include <vector>

namespace riemann {
namespace py = pybind11;
struct Hit {
    long long id;
    std::string text;
    double observed_at;
};

// Construct and destroy under the GIL, inside the interpreter lifetime.
class Database {
    py::object db;
public:
    explicit Database(const std::string& path, bool read_only = false)
        : db(py::module_::import("riemanndb").attr("MemoryDB")(
              path, py::arg("read_only") = read_only)) {}
    Database(const Database&) = delete;
    Database& operator=(const Database&) = delete;
    ~Database() {
        try { close(); }
        catch (py::error_already_set& e) { e.discard_as_unraisable("Database"); }
    }
    void close() {
        if (db) {
            db.attr("close")();
            db = py::object();
        }
    }
    long long remember(const std::string& caption) {
        return handle().attr("remember")(caption).cast<long long>();
    }
    std::vector<Hit> search(const std::string& query, int limit = 10) {
        std::vector<Hit> hits;
        for (auto row : handle().attr("search")(query, py::arg("limit") = limit,
                                               py::arg("reinforce") = false)) {
            hits.push_back({row.attr("id").cast<long long>(), row.attr("text").cast<std::string>(),
                            row.attr("observed_at").cast<double>()});
        }
        return hits;
    }
private:
    py::object& handle() {
        if (!db) throw std::logic_error("closed database");
        return db;
    }
};
}

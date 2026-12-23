#include "riemanndb.hpp"
int main() {
    pybind11::scoped_interpreter interpreter{};
    riemann::Database db(":memory:");
    auto id = db.remember("keys on table");
    return db.search("keys").at(0).id == id ? 0 : 1;
}

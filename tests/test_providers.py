import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from riemanndb import MemoryDB
from riemanndb.connectors import ollama_encoder, openai_encoder


class Providers(unittest.TestCase):
    def test_isolated_spaces(self):
        client = Mock()
        client.embeddings.create.return_value.data = [SimpleNamespace(embedding=[1.0, 0.0])]
        client.embed.return_value = {"embeddings": [[0.0, 1.0]]}
        with MemoryDB(":memory:") as db:
            for factory in (ollama_encoder, openai_encoder):
                adapter = factory(client, "v1")
                key = adapter.remember(db, "keys")
                self.assertEqual([r.id for r in adapter.search(db, "where")], [key])
        client.embed.return_value = {"embeddings": []}
        with self.assertRaises(ValueError):
            ollama_encoder(client, "v1").text("empty")

"""Optional local inference adapters. Load models once, outside sensor callbacks."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .database import MemoryDB


@dataclass(frozen=True)
class Encoder:
    space: str
    text: Callable[[str], Iterable[float]]
    image: Callable[[bytes], Iterable[float]] | None = None

    def remember(self, db: MemoryDB, caption: str, **fields):
        payload = fields.get("payload")
        if self.image and fields.get("modality") == "image" and payload:
            vector = self.image(payload)
        else:
            vector = self.text(caption)
        return db.remember(caption, vector=vector, space=self.space, **fields)

    def search(self, db: MemoryDB, question: str, **filters):
        return db.search(vector=self.text(question), space=self.space, **filters)


def sentence_encoder(directory, space, *, query_prefix=""):
    """Local sentence-transformers model, e.g. BGE."""
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(str(directory), local_files_only=True)

    def encode(text):
        return model.encode(text, normalize_embeddings=True).tolist()

    if not query_prefix:
        return Encoder(space, encode)

    class InstructionEncoder(Encoder):
        def search(self, db, question, **filters):
            return super().search(db, query_prefix + question, **filters)

    return InstructionEncoder(space, encode)


def vision_encoder(directory, space):
    """Local Hugging Face CLIP or SigLIP checkpoint."""
    from io import BytesIO

    import torch
    from PIL import Image
    from transformers import AutoModel, AutoProcessor

    model = AutoModel.from_pretrained(directory, local_files_only=True).eval()
    processor = AutoProcessor.from_pretrained(directory, local_files_only=True)

    @torch.inference_mode()
    def encode(**inputs):
        if "text" in inputs:
            tokens = processor(
                text=inputs["text"],
                padding="max_length",
                max_length=model.config.text_config.max_position_embeddings,
                truncation=True,
                return_tensors="pt",
            )
            vector = model.get_text_features(**tokens)
        else:
            pixels = processor(images=inputs["images"], return_tensors="pt")
            vector = model.get_image_features(**pixels)
        return getattr(vector, "pooler_output", vector)[0].tolist()

    def image(data):
        with Image.open(BytesIO(data)) as frame:
            return encode(images=frame.convert("RGB"))

    return Encoder(space, lambda text: encode(text=text), image)


def runtime_encoder(session, space, tokenize, output):
    """Pass a configured ONNX Runtime session (CPU, CUDA or TensorRT EP)."""

    def encode(text):
        vector = session.run([output], tokenize(text))[0]
        if vector.ndim != 2 or vector.shape[0] != 1:
            raise ValueError("expected one pooled embedding")
        return vector[0].tolist()

    return Encoder(space, encode)


def transcribe(model, audio, **options):
    """An already loaded faster-whisper model and a local path or audio stream."""
    segments, _ = model.transcribe(audio, **options)
    return "".join(segment.text for segment in segments).strip()


def describe(pipeline, image, prompt):
    """A local image-text-to-text pipeline, e.g. Qwen2.5-VL, and a PIL image."""
    messages = [
        {
            "role": "user",
            "content": [{"type": "image", "image": image}, {"type": "text", "text": prompt}],
        }
    ]
    return pipeline(text=messages, return_full_text=False)[0]["generated_text"]

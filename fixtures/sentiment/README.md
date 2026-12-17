# Sentiment v1 fixtures

The [official DistilBERT export](https://huggingface.co/distilbert/distilbert-base-uncased-finetuned-sst-2-english/tree/714eb0fa89d2f80546fda750413ed43d93601a13) is pinned in [manifest.json](manifest.json). The ONNX digest comes from its published large-file metadata. SHA-256 was computed over the pinned configuration and vocabulary files. Stage 2 will download and verify the full model bytes, check the dynamic batch axis and tensor contract, and validate expected labels against the worker. Model weights are fetched separately and are excluded from Git.

[Contract cases](contract-cases.json) include semantic label expectations, the UTF-8 byte boundary and token truncation. The repeat notation is only a fixture encoding for boundary inputs. The schema verification expands it to a string before validation. Expected labels describe what the real worker must confirm in Stage 2.

The [replay corpus](replay.json) is a synthetic, deterministic initial workload for infrastructure tests. It has six short, four medium and two long records. The bucket labels describe fixture groups, not tokenizer counts. The corpus supports comparable load generation and is too small for a model quality claim. The pilot can expand it before the benchmark is frozen.

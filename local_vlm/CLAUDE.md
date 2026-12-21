# local_vlm/ -- the local vision-language model

`LocalVLM` (`backend.py`) loads Qwen3.8-27B (`DEFAULT_MODEL_PATH` in
`__init__.py`, `/home/liu47/models/Qwen3.8-27B`) and answers image, multi-image,
video and text prompts. Every VLM step in the repo goes through it.

```bash
python3 local_vlm/download_model.py          # once, ~52 GB into /home/liu47/models/
```

- **Thinking stays OFF** (`enable_thinking=False`). The model's template turns
  it on by default; then it writes an analysis that mentions "yes/no", gets cut
  off by `max_new_tokens`, and the parser reads the question as the answer.
  Off is also ~10x faster.
- `parse_answer()` strips `<think>` blocks and takes the LAST yes/no; `None`
  means no answer (retried, never guessed).
- Loading takes ~15 min over NFS and ~55 GB of GPU memory. Pass a specific GPU
  (`device_map="cuda:N"`); pick it by free memory at run time.
- Generation is serialised per process behind a lock; image fetching runs
  outside it. `image_digests()` here is the fingerprint used by every dedupe.
- It fetches images itself with a browser-like User-Agent; some CDNs still
  refuse (AP).
- Results keep the hosted backend's shape (`status`, `answer`,
  `model_output`, ...) so callers need no branching.

# R4-9: the model and voice files job make uses. lockgen pins each repository to the commit its main branch has at that
# moment, downloads every file, and writes their SHA-256 and size (ci/fetchmodels.py pin). The result is reviewed and
# committed to next72h as ci/video-models.tsv.
# hf   REPO PATTERN            : into the offline cache (kokoro loads them with HF_HUB_OFFLINE=1)
# file REPO PATH DEST          : a file at DEST (under media/voices/)
hf   hexgrad/Kokoro-82M  config.json
hf   hexgrad/Kokoro-82M  kokoro-v1_0.pth
hf   hexgrad/Kokoro-82M  voices/*.pt
file rhasspy/piper-voices  ar/ar_JO/kareem/medium/ar_JO-kareem-medium.onnx       media/voices/ar_JO-kareem-medium.onnx
file rhasspy/piper-voices  ar/ar_JO/kareem/medium/ar_JO-kareem-medium.onnx.json  media/voices/ar_JO-kareem-medium.onnx.json

# The image mc-agent runs scripts/mc-map/mc-map.py in (built on the VM the first time a map is
# drawn; see "the world map" in scripts/mc-agent.py). Python and numpy, both pinned by digest,
# and nothing else: the script itself is mounted read-only at run time.
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
COPY requirements.txt /requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --require-hashes --only-binary :all: -r /requirements.txt
USER 65534:65534

# Where Atlas runs code that a model wrote about PyTorch-Ignite (lesson 8.4).
#
#   docker build -t atlas-sandbox-ignite:local sandbox-images/ignite
#
# Only what Ignite needs is in here, not Ignite itself: Atlas adds its files when it runs
# something, at the commit it has indexed. So the image is rebuilt when the requirements
# change, not with every commit.

# The Python version Ignite's contributing guide recommends.
FROM python:3.11-slim

# Another place to get PyTorch from, for networks that can't reach this one.
ARG TORCH_INDEX=https://download.pytorch.org/whl/cpu
# Without CUDA: a sandbox has no graphics card, and the CUDA build is several gigabytes.
RUN pip install --no-cache-dir torch==2.16.0+cpu \
      --index-url ${TORCH_INDEX} --extra-index-url https://pypi.org/simple

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# /src holds Ignite's files, and can't be written to: without this, each import would try to
# save compiled code there. HOME is a place that can be written.
ENV PYTHONPATH=/src PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
WORKDIR /src
USER 1000:1000

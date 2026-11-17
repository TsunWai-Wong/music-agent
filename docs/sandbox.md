# Sandbox image

Skill scripts will run in a Docker container (#21). This page covers the image.

The image has Python 3.12, bash, CA certificates and the packages of every skill script. The container has no network, so it can't download packages when it runs. The packages must already be in the image.

## Build

Run this from the repo root. Docker Desktop must be running.

```sh
docker build -f infra/sandbox/Dockerfile -t agent-sandbox:latest .
```

The tag must match `sandbox_image` in `config.toml`.

**Rebuild the image whenever a skill's packages change or a skill gets a new script.** The image only has the packages that were listed when it was built.

## How packages get in

Each Python script lists its packages inline (PEP 723):

```python
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
```

The build reads these blocks from `skills/*/scripts/*.py` with `uv pip install -r <script>`. A script without a block adds nothing.

Notes:
- All skills share one environment. If two skills need versions that conflict, the build fails.
- Versions are resolved at build time and are not pinned.
- `.sh` scripts get only bash and Python. Tools like `jq` or `curl` are not in the image.
- `infra/sandbox/Dockerfile.dockerignore` lets in only the skill scripts and `job-init`. `.env` never reaches the build.

## Jobs

`job-init` is the entrypoint and runs as PID 1. It runs one job, then exits.

```sh
job-init <job.tar> <result.tar>
```

1. It makes a work folder under `/tmp` and sets `HOME` inside it.
2. It unpacks the job tar. The tar holds `run.sh` and the script it runs. Paths outside the job folder are refused.
3. It runs `bash run.sh`.
4. It writes `stdout`, `stderr` and `exit_code` as a tar to the result path.

Exit code 0 means the result was written. The job's own exit code is in the `exit_code` file. Any other exit means init failed, and there is no result.

## Try it

```sh
mkdir -p /tmp/job && cd /tmp/job
echo 'python3 -c "import httpx"' > run.sh
tar -cf job.tar run.sh
docker run --rm --network none --read-only --tmpfs /tmp:size=100m \
  --cap-drop ALL --security-opt no-new-privileges --user 1000:1000 \
  -v "$PWD:/job" agent-sandbox:latest /job/job.tar /job/result.tar
tar -xOf result.tar exit_code   # 0
```

`tests/sandbox/test_job_init.py` runs the same check. It is skipped when Docker is not running or the image is not built.

# Sandbox image

Skill scripts can run in a Docker container. This page covers the image and how a run works.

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

## Runs

Set `SKILL_SCRIPT_BACKEND=docker` in `.env` to run skill scripts in the sandbox. `host` runs them as local processes. The `run_skill_script` tool returns the same JSON either way.

`DockerSandbox.run_script` in `agent/docker_sandbox.py` runs one script:

1. It picks the command for the file suffix from `sandbox_script_commands`. `.py` uses the image's `python3`, not uv.
2. It takes a slot. At most `sandbox_max_runs` containers run at once. Slot i runs as uid `sandbox_uid_base + i`. A call that waits longer than `skill_script_timeout_seconds` fails with "Sandbox busy".
3. It makes a 0700 folder under `sandbox_run_dir` and writes `job.tar` there. The tar holds the script and a `run.sh` like this:
   ```sh
   exec env 'SPOTIFY_CLIENT_ID=...' python3 spotify_facts.py --artists 5
   ```
   Every word is quoted with `shlex`. Only the skill's own vars from `[skill_script_env]` go in. The host's `PATH` and `HOME` stay out.
4. It starts a new container with `--network none`, `--read-only`, `--cap-drop ALL`, `no-new-privileges` and the memory, CPU and pids limits. The folder is mounted at `/job`.
5. It reads the result tar. If `docker run` itself fails, its exit code and stderr are returned.
6. It deletes the folder and frees the slot.

After `skill_script_timeout_seconds`, the app runs `docker rm -f` on the container. Killing only the `docker run` process leaves the container running. The timeout includes the container start, which takes about 2.5 seconds on Docker Desktop.

`run_job(files, command, env)` does steps 2 to 6 for any files and command. Use it later to run code the agent writes. Pass no env, since that code could print any secret it gets.

Limits:
- There is no network. A skill that calls an API, such as `build-music-profile`, fails with a name-resolution error until #22.
- The run folder is mounted read-write, so a script can write files to it. Only the timeout limits how much.
- The uid per slot works on Docker Desktop, which lets any container uid use a mounted folder. On Linux, uid 20000 can't open a 0700 folder owned by the app user. Linux needs a `chown` per run, or Firecracker.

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

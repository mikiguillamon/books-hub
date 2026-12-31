"""Use exact image IDs from the local development project for offline probes."""

import re
import subprocess


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def docker(*args, body=None, timeout=40):
    process = subprocess.run(["docker", *args], input=body, stdout=subprocess.PIPE, timeout=timeout)
    require(process.returncode == 0, f"Docker {args[0]} failed")
    return process.stdout.decode().strip()


def running_image(service):
    source = docker("compose", "ps", "-q", service)
    require(re.fullmatch(r"[a-f0-9]{12,64}", source), f"Expected one running {service} service")
    project = docker(
        "inspect", "--format", '{{index .Config.Labels "com.docker.compose.project"}}', source
    )
    require(project == "personal-library-dev", "Expected local development project")
    image = docker("inspect", "--format", "{{.Image}}", source)
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", image), "Expected immutable local image")
    return image

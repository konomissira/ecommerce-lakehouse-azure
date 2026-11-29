"""Write .env.azure from what Terraform and Databricks report right now.

    python -m lakehouse.azure_env          # or: make azure-env

The Azure workspace is recreated every session (`make tf-apply`, then
`make tf-destroy`), and each time its URL and SQL warehouse ID change. Copying
them by hand every session is slow and error-prone, so this reads:

- the workspace URL from `terraform output`;
- the SQL warehouse ID from `terraform output` too (Terraform creates it);

and writes the settings the Makefile needs when you run `make ... ENV=azure`.
The file holds no secrets: tokens are still fetched at run time.
"""

from __future__ import annotations

import configparser
import json
import subprocess
import sys
from pathlib import Path

from lakehouse.setup_workspace import SetupError

PROFILE = "azure"
TARGET = Path(".env.azure")


def host_without_scheme(url: str) -> str:
    host = url.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
    if not host or "/" in host:
        raise SetupError(f"not a workspace URL: {url!r}")
    return host


def render(workspace_url: str, warehouse_id: str) -> str:
    """The contents of .env.azure."""
    if not warehouse_id or not warehouse_id.isalnum():
        raise SetupError(f"not a warehouse ID: {warehouse_id!r}")
    host = host_without_scheme(workspace_url)
    return (
        "# Written by `make azure-env` from Terraform and the Azure workspace.\n"
        "# Regenerate it after every `make tf-apply`: the URL and IDs change.\n"
        f"DATABRICKS_CONFIG_PROFILE={PROFILE}\n"
        f"DBT_DATABRICKS_HOST={host}\n"
        f"DBT_DATABRICKS_HTTP_PATH=/sql/1.0/warehouses/{warehouse_id}\n"
        f"BUNDLE_VAR_warehouse_id={warehouse_id}\n"
    )


def forget_profile(config: Path, profile: str = PROFILE) -> bool:
    """Remove one profile from ~/.databrickscfg; return True if it was there.

    The Azure workspace is new every session, so the `azure` profile from the last
    session points at a workspace that no longer exists, and the CLI refuses to
    repoint a profile at a different host. Every other profile is left untouched.
    """
    if not config.exists():
        return False
    parser = configparser.RawConfigParser()
    parser.optionxform = str  # keep keys exactly as the CLI wrote them
    parser.read(config)
    if not parser.has_section(profile):
        return False
    parser.remove_section(profile)
    with config.open("w") as handle:
        parser.write(handle)
    return True


def terraform_output(name: str, infra: Path = Path("infra")) -> str:  # pragma: no cover
    result = subprocess.run(
        ["terraform", f"-chdir={infra}", "output", "-json", name],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SetupError(f"terraform output {name} failed; run `make tf-apply` first")
    return json.loads(result.stdout)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover
    args = sys.argv[1:] if argv is None else argv
    if args == ["--forget-profile"]:
        removed = forget_profile(Path.home() / ".databrickscfg")
        print(f"Removed the old `{PROFILE}` profile" if removed else f"No `{PROFILE}` profile yet")
        return 0
    try:
        url = terraform_output("workspace_url")
        warehouse_id = terraform_output("warehouse_id")
        TARGET.write_text(render(url, warehouse_id))
    except SetupError as exc:
        print(f"Could not write {TARGET}: {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {TARGET} for {url} (warehouse {warehouse_id})")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

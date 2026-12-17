"""Config Agent owns domain configuration. YAML files are the source of truth."""
import logging
import os
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse


class Domain(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, str_min_length=1)

    id: str = Field(pattern=r"^[a-z][a-z0-9._-]*$")
    name: str
    version: str
    description: str = Field(max_length=400)
    enabled: bool = True
    intents: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)


def load_domains(directory: Path) -> list[dict]:
    paths = sorted([*directory.glob("*.yaml"), *directory.glob("*.yml")])
    if not paths:
        raise ValueError(f"No domain definitions in {directory}")
    domains = {}
    owners = {}
    for path in paths:
        domain = Domain.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        if domain.id != path.stem or domain.id in domains:
            raise ValueError(f"Domain ID must be unique and match filename: {path.name}")
        if domain.enabled:
            for intent in domain.intents:
                key = intent.casefold()
                if key in owners:
                    raise ValueError(f"Duplicate intent {intent} in {owners[key]} and {path.name}")
                owners[key] = path.name
        domains[domain.id] = domain.model_dump()
    return list(domains.values())


def domains_endpoint(request):
    try:
        definitions = load_domains(Path(os.getenv("ERMES_DOMAINS_DIR", "domains")))
    except (OSError, ValueError, yaml.YAMLError):
        logging.getLogger(__name__).exception("Invalid domain registry")
        return JSONResponse({"error": "Domain registry unavailable"}, status_code=503)
    return JSONResponse({"domains": definitions})


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Validate and list Config Agent domain definitions")
    parser.add_argument("directory", type=Path, nargs="?", default=Path(os.getenv("ERMES_DOMAINS_DIR", "domains")))
    for item in load_domains(parser.parse_args().directory):
        print(item["id"], item["version"], "enabled" if item["enabled"] else "disabled", item["intents"])

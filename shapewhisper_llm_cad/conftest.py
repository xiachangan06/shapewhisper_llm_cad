"""Keep local test runs independent of other Windows accounts and invocations."""

from pathlib import Path
import tempfile

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    # Run before pytest creates its TempPathFactory. Respect an explicit override.
    if config.option.basetemp is not None:
        return
    output = config.rootpath / "output"
    output.mkdir(exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="t-", dir=output))
    # Give pytest a new child path: --basetemp clears an existing directory.
    # Retain this run's artifacts for diagnosis without accessing any older run.
    config.option.basetemp = str(run_dir / "tmp")

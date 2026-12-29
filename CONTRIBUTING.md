# Contributing to Tapo Local

Thanks for helping. Bug reports and device suggestions are welcome even if you do not write code.

## Branch policy

- **dev:** All ongoing development, documentation updates, and tests. Open working pull requests against dev.
- **main:** The public release branch. Only tested changes are promoted from dev to main through a release pull request.
- The only long-lived branches are dev and main. The maintainer has explicitly authorized temporary dev-0.9.x work while 0.8.8 remains qualified on dev. Do not push development fixes directly to main.

## Before submitting a change

1. Check [existing issues](https://github.com/gigabytegrove/tapo-local/issues).
2. Read [README.md](README.md), [SUPPORTED_DEVICES.md](SUPPORTED_DEVICES.md), and the [changelog](CHANGELOG.md).
3. Keep your change focused. Preserve the Home Assistant domain (tapo_local), existing config entries, device IDs, saved sessions and entity identities.
4. Add tests for behavior changes and explain any live hardware tests you did or could not do.
5. Update the changelog for visible changes. Write it in ordinary language: what changed, who is affected, what to do after upgrading, and any limitations.
6. Do not commit passwords, tokens, encryption keys, pairing codes, private sessions, or full unredacted diagnostic exports.

## Run tests for developers

Use Python 3.13 in a separate development environment, from the repository root. GitHub Actions are disabled and must not be added; all validation and publication are maintainer-controlled.

~~~bash
python3 -m pip install 'python-kasa[speedups]==0.11.0.1' 'ecdsa==0.19.1' 'passlib==1.7.4'
# Repeat the tests in separate environments for 0.12.0 and 0.13.0.
python3 -m compileall -q custom_components/tapo_local
python3 -m unittest discover -s tests -v
python3 tools/render_release_notes.py "$(python3 -c 'import json; from pathlib import Path; print(json.loads(Path("custom_components/tapo_local/manifest.json").read_text())["version"])')"
~~~

The Home Assistant end-to-end tests run the integration inside a real Home Assistant core against a simulated HS300. They need a separate environment with the Python version required by the current Home Assistant release, and local ports TCP 9999 and UDP 20002 must be free:

~~~bash
python3 -m pip install 'pytest-homeassistant-custom-component==0.13.316' 'python-kasa==0.13.0' 'ecdsa==0.19.1' 'passlib==1.7.4' 'PyTurboJPEG==1.8.0' 'ha-ffmpeg==3.2.2' 'av==16.0.1' 'habluetooth==6.1.0' 'bluetooth-data-tools==1.28.4'
python3 -m pytest tests/ha -o asyncio_mode=auto
~~~

The shared DL-series protocol implementation lives in `dlklap_backend.py` and `dlklap_auth.py`. Keep legacy persisted configuration and private storage identifiers unchanged when refactoring Python modules. These commands are for a separate development environment, not for installing Tapo Local inside Home Assistant. Normal Home Assistant installations manage their Python dependencies automatically.

## Release notes and reviews

- The installed version is read from custom_components/tapo_local/manifest.json.
- Add a matching version heading to CHANGELOG.md before requesting a public version bump.
- Use **Added**, **Changed**, **Fixed**, **Security**, **Upgrade notes**, and **Known limitations** when relevant. Do not invent tests or claim real-device verification based on automated tests.
- A public version is released only after a reviewed dev-to-main pull request and passing validation. Documentation-only dev commits do not change the public version.
- Follow the [pull request template](.github/PULL_REQUEST_TEMPLATE.md), [security policy](SECURITY.md), and [code of conduct](CODE_OF_CONDUCT.md).

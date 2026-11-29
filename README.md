# Elisa agent package index

The index of expert packages for the [Elisa agent](https://github.com/torarinvik/elisa-agent).
It holds metadata only: one immutable record per published package version,
`packages/NAME/VERSION.json`, and one per release of the agent core,
`core/VERSION.json`. The code stays in each package's own git
repository and the weights and data stay where they are published.

    elisa-agent add nca-zipa             # the highest published version
    elisa-agent add nca-zipa@0.1.0 --with large/model.fp16.onnx

`add` installs the code at the recorded commit and downloads each required
file, refusing bytes whose size or SHA-256 differ from the record. When the
record names a `lock`, it installs exactly the dependencies that file pins.

## A record

```json
{
  "elisa-package": 1,
  "name": "nca-example", "version": "0.1.0", "summary": "What it does.",
  "code": {"git": "https://github.com/owner/nca-example", "commit": "<40 hex>", "license": "MIT"},
  "requires": {"core": ">=0.1.0", "python": ">=3.11"},
  "contributes": ["nca.example"],
  "blobs": [
    {"name": "model.onnx", "sha256": "<64 hex>", "bytes": 131607660,
     "sources": [{"huggingface": "owner/model", "revision": "<40 hex>", "file": "model.onnx"}],
     "license": "CC-BY-4.0", "attribution": "Authors, title, year, address; changes made",
     "optional": false}
  ],
  "lock": {"file": "requirements.lock", "sha256": "<64 hex>"}
}
```

- The commit and the digests are the identity. Locations only say where to
  fetch, so a branch or tag is never recorded.
- `contributes` lists the package's `nca.packages` entry-point names.
- A blob source is `{"huggingface", "revision", "file"}` or `{"url", "doi"}`.
- Weights may ship inside a distribution when each file is at most 16 MiB and
  all together at most 32 MiB. Larger weights are blobs. Data sets are always
  blobs. Formats that can run code when loaded are not accepted.
- `lock` is optional. It names a requirements file in the package at that
  commit, with the SHA-256 of the file itself. The file pins by hash every
  dependency the package adds to those the core's own lock pins, for every
  platform, and what builds the package when the core does not already pin
  it. With a `lock`, `add` refuses a file whose digest differs from the
  record, installs exactly what it pins, each file checked against its hash,
  and then the package itself without resolving or downloading anything
  more. It refuses a lock that would change the version of anything already
  installed, so a package cannot move what the core's lock pins. Without a
  `lock` the installer resolves the dependencies and `add` says that they are
  not pinned.

## Publishing a version

A package keeps `elisa-package.json` at the root of its repository, without
`code.commit` and without `lock`: `publish` records the commit, and the
digest of `requirements.lock` when the package has that file at its root. To
publish the version at a commit:

    python3 tools/index.py publish https://github.com/owner/nca-example [COMMIT]
    python3 tools/index.py check

and open a pull request with the new file. A record is refused when

- the code has no licence (`code.license` must be an SPDX expression),
- a required blob has no source, or a published blob has no licence or
  attribution,
- any field is missing, malformed or unknown.

Published versions are never changed or removed; a correction is a new
version. The check on every pull request enforces this.

## The agent core

The index also pins each release of the agent core itself, one immutable
record per version in `core/VERSION.json`:

```json
{
  "elisa-agent-core": 1,
  "version": "0.1.0",
  "code": {"git": "https://github.com/owner/elisa-agent", "commit": "<40 hex>", "license": "MIT"},
  "requires": {"python": ">=3.11"},
  "lock": {"file": "requirements.lock", "sha256": "<64 hex>"}
}
```

`lock` is optional. It names a requirements file in the core at that commit
that pins every dependency of the core, and what builds it, by hash, together
with the SHA-256 of the file itself.

    elisapkg agent install          # the highest published core version
    elisapkg agent install 0.1.0

`elisapkg agent install` creates a Python environment and installs the core
at the recorded commit into it. With a `lock` it refuses a requirements file
whose digest differs from the record, installs exactly the dependencies the
file pins, each checked against its hash, and resolves nothing else. Without
one it lets the installer resolve the dependencies and says that they are not
pinned. To publish the core at a commit:

    python3 tools/index.py publish-core https://github.com/owner/elisa-agent [COMMIT]
    python3 tools/index.py check

The version, licence and Python requirement are read from the `[project]`
table of the core's `pyproject.toml`, and `lock` is recorded when the core has
a `requirements.lock` at its root. A core without a licence is refused,
like a package, and a published core version is never changed or removed.

## Trust

A published version cannot be altered without changing its commit or its
digests, and `elisa-agent` refuses anything that does not match. The index
itself is not yet signed, so its maintainers are trusted to review what is
added. Installing a package runs its code with the installing user's
permissions.

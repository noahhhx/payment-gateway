# Initial Setup

## Nix & Devenv

My machine runs NixOS, so Nix already manages my tools. [devenv](https://devenv.sh) lets me declare the ones this project needs in `devenv.nix`, currently a JDK, Maven and MkDocs.

`devenv.lock` pins the exact versions. Anyone who clones the repo gets the same tools, and so does CI. Nothing is installed globally, so other projects can use a different JDK.

The cost is that contributors need Nix. Without it, they can install the tools themselves, but the versions may drift.

## Java & Springboot

- use it for work
- mature ecosystem
- would have liked to use rust
- root pom
- spotless
- Specify + Nullaway

## The bank gateway

## MkDocs

[MkDocs](https://www.mkdocs.org) turns the Markdown in `docs/` into a searchable site, with the [Material](https://squidfunk.github.io/mkdocs-material/) theme. The files still read well on GitHub, and docs change in the same commit as the code.

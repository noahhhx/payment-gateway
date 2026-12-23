# Initial Setup

## Nix & Devenv

My machine runs NixOS, so Nix already manages my tools. [devenv](https://devenv.sh) lets me declare the ones this project needs in `devenv.nix`, currently a JDK and Maven.

`devenv.lock` pins the exact versions. Anyone who clones the repo gets the same tools, and so can CI. Nothing is installed globally, so other projects can use a different JDK.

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

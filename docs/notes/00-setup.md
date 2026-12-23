# Initial Setup

## Nix & Devenv

My machine runs NixOS, so Nix already manages my tools. [devenv](https://devenv.sh) lets me declare the ones this project needs in `devenv.nix`, currently a JDK, Maven and MkDocs.

`devenv.lock` pins the exact versions. Anyone who clones the repo gets the same tools, and so does CI. Nothing is installed globally, so other projects can use a different JDK.

The cost is that contributors need Nix. Without it, they can install the tools themselves, but the versions may drift.

## Java & Spring Boot

I would have liked to use Rust, but I use Java and Spring Boot at work, and the ecosystem is mature. So it is the sensible choice.

The root `pom.xml` holds the shared versions and build rules. The application lives in the `gateway` module, and any module added later inherits the same rules.

Two of those rules fail the build:

- [Spotless](https://github.com/diffplug/spotless) rejects code that isn't in google-java-format, so diffs only show real changes.
- [NullAway](https://github.com/uber/NullAway) rejects code that could dereference a null. Types are non-null unless marked with [JSpecify's](https://jspecify.dev) `@Nullable`.

The cost is some setup. NullAway runs inside the compiler through [Error Prone](https://errorprone.info), which needs the JDK flags in `.mvn/jvm.config`. Every new package also needs a `package-info.java` marked `@NullMarked`.

## The mock bank

The exercise provides a [mock bank](https://github.com/benx421/payment-gateway/tree/main/bank) for the gateway to call. It is a git submodule in `mock-bank/`, which pins the exact commit and keeps the author's code separate from mine.

The root `compose.yaml` includes the bank's own Compose file, so `docker compose up` works from the root without a second copy of its config.

## MkDocs

[MkDocs](https://www.mkdocs.org) turns the Markdown in `docs/` into a searchable site, with the [Material](https://squidfunk.github.io/mkdocs-material/) theme. The files still read well on GitHub, and docs change in the same commit as the code.

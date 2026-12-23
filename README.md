# payment gateway

A learning exercise based on *benx421's* [Backend Engineer Path](https://github.com/benx421/backend-engineer-path) & [Payment Gateway](https://github.com/benx421/payment-gateway).

The intention is obviously for this not be done with AI, this is a slightly different take on it. It would be easy to say "hey claude solve the problem in this repo" and we would get a half baked, mostly correct implementation. The same holds for many tasks we now have to do in our jobs. This repo instead takes an approach that gives a better understanding of the problem and gives us more confidence we are solving the problem at hand.

## Setup

Install [devenv](https://devenv.sh/getting-started/), then run `devenv shell` to get the JDK, Maven and MkDocs. If you use [direnv](https://direnv.net), run `direnv allow` once to load them whenever you enter the directory.

## Build and run

In the devenv shell:

```sh
mvn verify                         # compile, test and check formatting
mvn spotless:apply                 # fix formatting
mvn -pl gateway spring-boot:run    # start on localhost:8080
```

## Documentation

Read the docs at [noahhhx.github.io/payment-gateway](https://noahhhx.github.io/payment-gateway/). To preview changes, run `mkdocs serve` in the devenv shell.

- [Notes](docs/notes/README.md): a record of the approaches I take as I progress through the project.
- [Design](docs/design/README.md): requirements, architecture, and decisions.

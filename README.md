[![Create release](https://github.com/247dink/placards-client-linux/actions/workflows/test.yml/badge.svg)](https://github.com/247dink/placards-client-linux/actions/workflows/test.yml)

# Placards Linux Client
Placards digital sign client for Linux.

## Installation
You can install Placards using this one-liner:

```bash
curl https://raw.githubusercontent.com/247dink/placards-client-linux/refs/heads/master/install.sh \
    | SERVER_URL=https://signage.example.com/placards/ /bin/sh -x
```

`SERVER_URL` (required) is the Placards server. Set
`IGNORE_CERTIFICATE_ERRORS=true` only if the server uses a self-signed
certificate. `BRANCH` (default `master`) is the branch or tag to install.

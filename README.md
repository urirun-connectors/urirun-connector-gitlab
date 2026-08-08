# urirun-connector-gitlab

Governed GitLab.com and self-managed GitLab operations exposed as URI
Processes. Mutations require an exact observed head and idempotency key, then
perform an independent read-back and return the shared forge receipt.

Configuration uses secret references, never literal tokens:

```sh
export GITLAB_API_URL=https://gitlab.com/api/v4
export GITLAB_TOKEN_REF=getv://GITLAB_TOKEN
export URIRUN_SECRET_ALLOW=getv://GITLAB_TOKEN
```

Licensed under Apache-2.0.

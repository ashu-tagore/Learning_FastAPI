# sandbox-images

One folder per target repository, with the image in which Atlas's agent runs scripts about it (lesson 8.4). The image holds what the project needs, not the project: Atlas adds its files at the commit of the run.

```bash
cd atlas && docker compose build sandbox-ignite
```

To add a repository: a folder with a `Dockerfile` (dependencies only, user 1000, working directory `/src`), a build-only service in `atlas/compose.yml`, an entry in the setting `SANDBOX_IMAGES`, and a job in `.github/workflows/sandbox-images.yml` that runs some of the project's own tests in it.

`requirements.txt` is generated from `requirements.in`; its first lines say how.

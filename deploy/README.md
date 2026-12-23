# Deploying Money Hater to Kubernetes

## Prerequisites

1. A Kubernetes cluster with an ingress controller (manifests assume `nginx`).
2. The **CloudNativePG operator** installed cluster-wide:
   ```bash
   kubectl apply --server-side -f \
     https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.25/releases/cnpg-1.25.0.yaml
   ```
3. The application image pushed somewhere the cluster can pull
   (`docker build -t ghcr.io/jeeyo/money-hater:latest . && docker push …`).

## Deploy

```bash
# 1. Namespace + database + storage + app
kubectl apply -k deploy/

# 2. Application secrets (after the namespace exists)
kubectl -n money-hater create secret generic money-hater-secrets \
  --from-literal=JWT_SECRET="$(openssl rand -hex 32)" \
  --from-literal=LLM_MODEL="gpt-4.1-mini" \
  --from-literal=OPENAI_API_KEY="sk-..." \
  --from-literal=GOOGLE_MAPS_API_KEY="AIza..."
```

To put a Cloudflare Turnstile challenge on the sign-in and sign-up forms, add
both of its keys to the same secret — either both or neither, since the
container refuses to start half-configured:

```bash
kubectl -n money-hater create secret generic money-hater-secrets \
  --from-literal=TURNSTILE_SITE_KEY="0x4AAA..." \
  --from-literal=TURNSTILE_SECRET_KEY="0x4AAA..." \
  … # the literals above
```

The site key is public and the API hands it to the browser at runtime, so the
same image works with or without the challenge — nothing is baked in at build.

Edit `ingress.yaml` for your hostname/TLS before applying, and set the image
tag in `kustomization.yaml`.

## How the pieces fit

- **`postgres-cluster.yaml`** — a CloudNativePG `Cluster` (2 instances, 10Gi).
  The operator provisions the `moneyhater` database and writes the app user's
  connection URI into Secret **`money-hater-db-app`** (key `uri`); the
  Deployment reads `DATABASE_URL`/`QUEUE_DATABASE_URL` from it. The backend
  rewrites the URI for its two drivers (asyncpg for the app, psycopg for the
  Procrastinate queue) automatically.
- **`media-pvc.yaml`** — filesystem storage for originals + thumbnails.
  Postgres stores metadata only, so the CNPG backups stay small; back up the
  PVC with your volume snapshot tooling.
- **`deployment.yaml`** — one pod with:
  - an **initContainer** running `alembic upgrade head` + the Procrastinate
    schema (idempotent, safe on every rollout);
  - the **api** container (FastAPI serving `/api` and the built SPA);
  - the **worker** container (image analysis pipeline).
  api + worker are colocated deliberately: a ReadWriteOnce PVC can only be
  mounted by one node. `strategy: Recreate` prevents rollouts from deadlocking
  on the volume.
- Vision analysis and place naming (Google) degrade gracefully: leave either
  out of the secret and the rest keeps working.
- **Next-stop suggestions need both keys.** They run an OpenAI agent with the
  hosted web search tool (for what is on locally today) plus Google Places (for
  real, nearby candidates), so they are switched off unless `OPENAI_API_KEY` and
  `GOOGLE_MAPS_API_KEY` are both present. `DAILY_RECOMMENDATION_CAP` bounds the
  spend per user per day.
- The web search tool only exists on OpenAI's Responses API, which is why
  `LLM_MODEL` is an OpenAI model name rather than any provider you like.
- Suggestions run on the **worker**, on its own `recommend` queue, so a slow
  model call never holds an HTTP request open through the ingress.

## Rebuilding thumbnails

Thumbnails made before photo orientation was applied can be sideways. Once the
new image is rolled out, regenerate them all from the originals:

```bash
kubectl -n money-hater exec deploy/money-hater -c worker -- \
  python -m app.worker.rebuild_thumbs
```

It is safe to run again. A missing or unreadable original is logged and skipped,
keeping its old thumbnail, and the command ends with rebuilt/skipped counts. It
does not re-run photo analysis or change expenses.

Browsers may keep showing the old thumbnail for up to a day
(`Cache-Control: max-age=86400`).

## Scaling up later

Single-pod is plenty for personal use. To scale horizontally:

1. Move the media PVC to a ReadWriteMany StorageClass (NFS, CephFS, EFS, …) —
   or swap `app/services/storage.py` for S3/MinIO.
2. Split `worker` into its own Deployment and raise `replicas` on both — the
   Procrastinate queue already coordinates competing workers through Postgres.
3. Add CNPG `backup:` config (see comments in `postgres-cluster.yaml`).

## Ops quick reference

```bash
kubectl -n money-hater get cluster money-hater-db     # database health
kubectl -n money-hater logs deploy/money-hater -c worker -f
kubectl -n money-hater exec -it money-hater-db-1 -- psql moneyhater
```

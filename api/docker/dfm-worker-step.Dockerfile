# DFM worker as a container-image Lambda, with STEP support (phase 9).
#
# Why an image: build123d + Open CASCADE are ~700 MB installed. A zip Lambda (and its layers) is
# capped at 250 MB unzipped; an image Lambda can be up to 10 GB. The other three functions stay
# small zip Lambdas. See docs/architecture.md, "STEP support: zip vs image Lambda".
#
# Build (from api/):  docker build --platform linux/arm64 -f docker/dfm-worker-step.Dockerfile -t cad-instant-quote-dfm-step .
FROM public.ecr.aws/lambda/python:3.12-arm64

# Open CASCADE's Python bindings link against libGL even in the no-VTK build; the slim Lambda
# base image (Amazon Linux 2023) doesn't include it.
RUN dnf install -y mesa-libGL && dnf clean all

COPY requirements.txt requirements-step.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-step.txt

COPY app/ ${LAMBDA_TASK_ROOT}/app/

ENV STEP_ENABLED=true
CMD ["app.workers.dfm_worker.lambda_handler"]

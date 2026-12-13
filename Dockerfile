FROM --platform=$BUILDPLATFORM golang:1.27.5-alpine AS rclone-build

ARG RCLONE_VERSION=v1.76.1
ARG TARGETOS
ARG TARGETARCH
ARG TARGETVARIANT

# Cross-compile the same release for every image architecture.
RUN mkdir /out \
    && go mod download "github.com/rclone/rclone@${RCLONE_VERSION}" \
    && cd "$(go env GOMODCACHE)/github.com/rclone/rclone@${RCLONE_VERSION}" \
    && CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" \
        GOARM="${TARGETVARIANT#v}" \
        go build -trimpath -ldflags="-s -w" -o /out/rclone .


FROM python:3.11.9-alpine AS build

WORKDIR /app

# Build deps for pip packages that need compilation
RUN apk add --no-cache --virtual .build-deps gcc musl-dev

# Install python deps
COPY requirements.txt /app/
RUN pip install --no-cache-dir \
    --trusted-host pypi.org \
    --trusted-host files.pythonhosted.org \
    --trusted-host pypi.python.org \
    -r requirements.txt

FROM python:3.11.9-alpine AS runtime

WORKDIR /app

# Copy installed deps from build stage
COPY --from=build /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages

# Copy rclone to the path expected by the app (matches code default: ./rclone/rclone)
COPY --from=rclone-build /out/rclone /app/rclone/rclone

# Copy app source code
COPY . /app

CMD ["python", "media_downloader.py"]

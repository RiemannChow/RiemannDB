FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY riemanndb/ riemanndb/
RUN python -m pip wheel --no-deps . -w /wheels

FROM python:3.12-slim
COPY --from=build /wheels /wheels
RUN python -m pip install --no-cache-dir --no-index /wheels/*.whl && mkdir /data && chown 10001 /data
WORKDIR /data
USER 10001:10001
ENTRYPOINT ["riemanndb-admin"]
CMD ["--help"]

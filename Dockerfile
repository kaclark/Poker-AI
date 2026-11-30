FROM python:3.12-slim AS build

WORKDIR /app
RUN pip install --no-cache-dir neat-python==1.1.0
COPY poker.py model_io.py browser_game.py train.py viewer.py web.py neat_config.ini ./
COPY web/ ./web/
COPY winner.pkl ./winner.pkl
RUN python web.py --model winner.pkl

FROM python:3.12-slim
RUN pip install --no-cache-dir neat-python==1.1.0
COPY --from=build /app/dist/ /site/
COPY poker.py model_io.py multiplayer.py server.py bug_reports.py /app/
RUN mkdir /data && chown 65532:65532 /data
WORKDIR /app
USER 65532:65532
EXPOSE 7373
CMD ["python", "/app/server.py"]

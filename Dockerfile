FROM python:3.12-slim AS build

WORKDIR /app
RUN pip install --no-cache-dir neat-python==1.1.0
COPY poker.py model_io.py browser_game.py train.py viewer.py web.py neat_config.ini ./
COPY web/ ./web/
COPY winner.pkl ./winner.pkl
RUN python web.py --model winner.pkl

FROM python:3.12-slim
COPY --from=build /app/dist/ /site/
COPY static_server.py /app/static_server.py
USER 65532:65532
EXPOSE 7373
CMD ["python", "/app/static_server.py"]

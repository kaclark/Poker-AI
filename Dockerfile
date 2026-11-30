FROM python:3.12-slim AS build

WORKDIR /app
RUN pip install --no-cache-dir neat-python==1.1.0
COPY poker.py model_io.py browser_game.py train.py viewer.py web.py neat_config.ini ./
COPY web/ ./web/
COPY winner.pkl ./winner.pkl
RUN python web.py --model winner.pkl

FROM nginx:1.27-alpine
COPY --from=build /app/dist/ /usr/share/nginx/html/
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80

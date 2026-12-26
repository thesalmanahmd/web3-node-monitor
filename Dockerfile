FROM python:3.13-slim
WORKDIR /app
COPY node_monitor.py .
USER 10001
EXPOSE 9400
CMD ["python", "node_monitor.py", "serve", "--host", "0.0.0.0"]

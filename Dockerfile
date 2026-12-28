FROM python:3.11-bookworm
WORKDIR /workspace/ai-engineering-evals
RUN for repo in ai-engineering-harness ai-engineering-evals; do \
      git config --system --add safe.directory "/workspace/$repo"; done
ENV PYTHONDONTWRITEBYTECODE=1
COPY docker/entry.py /opt/entry.py
ENTRYPOINT ["python3","-I","/opt/entry.py"]

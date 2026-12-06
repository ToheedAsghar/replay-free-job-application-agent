# Tag matches the pinned playwright==1.65.2 in pyproject.toml; Chromium and its system libraries are included.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble

ENV PIP_BREAK_SYSTEM_PACKAGES=1
WORKDIR /app
COPY pyproject.toml ./
# install the pinned dependencies from pyproject.toml; the code runs from /app (no package install needed)
RUN python -c "import tomllib; print(*tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies'], sep='\n')" \
      > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt
COPY jobagent ./jobagent
COPY mock_ats ./mock_ats
COPY test_data ./test_data
COPY docker ./docker
RUN mkdir -p storage && chown -R pwuser:pwuser /app
ENV PYTHONPATH=/app

# no .env, profile or storage in the image: mount the profile and pass the key at run time, e.g.
#   docker run --rm -v ~/.jobagent:/home/pwuser/.jobagent:ro -e OPENAI_API_KEY jobagent <url>
USER pwuser
ENTRYPOINT ["python", "-m", "jobagent.apply"]
CMD ["--help"]

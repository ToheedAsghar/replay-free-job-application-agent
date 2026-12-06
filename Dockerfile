# Tag matches the pinned playwright==1.65.2 in pyproject.toml; Chromium and its system libraries are included.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble

ENV PIP_BREAK_SYSTEM_PACKAGES=1
WORKDIR /app
COPY pyproject.toml ./
# Install the pinned dependencies straight from pyproject.toml (one place for the pins). The project itself is
# not pip-installed: it runs from /app, where `python -m jobagent.apply` finds it and its storage/ and test_data/.
RUN python -c "import tomllib; print(*tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies'], sep='\n')" \
      > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt
COPY --chown=pwuser:pwuser jobagent ./jobagent
COPY --chown=pwuser:pwuser mock_ats ./mock_ats
COPY --chown=pwuser:pwuser test_data ./test_data
COPY --chown=pwuser:pwuser docker ./docker
RUN mkdir storage && chown pwuser:pwuser storage
ENV PYTHONPATH=/app

# no .env, profile or storage in the image: mount the profile and pass the key at run time, e.g.
#   docker run --rm -v ~/.jobagent:/home/pwuser/.jobagent:ro -e OPENAI_API_KEY jobagent <url>
#   (Gemini: -e LLM_PROVIDER=gemini -e GEMINI_API_KEY instead)
USER pwuser
ENTRYPOINT ["python", "-m", "jobagent.apply"]
CMD ["--help"]

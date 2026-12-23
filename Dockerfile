# governed-ontology: the CLI, the REST API (`api`) and the MCP server (`mcp`) in one image.
#   docker build -t governed-ontology .
#   docker run --rm -e ONTOLOGY_DSN=postgresql://... governed-ontology status --graph shopgraph
FROM python:3.12-slim

# The MCP Registry proves the image is ours by this label; it equals `name` in server.json.
LABEL io.modelcontextprotocol.server.name="io.github.workdd/governed-ontology"

RUN useradd --create-home --uid 10001 app
WORKDIR /opt/governed-ontology
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir --disable-pip-version-check ".[mcp,mariadb,neo4j]"

USER 10001
ENV PYTHONUNBUFFERED=1
EXPOSE 8080
ENTRYPOINT ["governed-ontology"]
CMD ["--help"]

# The API image with simulated Google accounts, to try the Helm chart:
#   docker build -f tests/demo.Dockerfile -t chunkvault-api:demo tests
ARG API=chunkvault-api
FROM $API
COPY . /demo/tests
ENV PYTHONPATH=/demo
ENTRYPOINT ["python", "-m", "tests.demo"]
CMD ["serve", "--host", "0.0.0.0"]

FROM python:3.13-slim-trixie

# Install weasyprint dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    libharfbuzz0b \
    libharfbuzz-subset0 \
    fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements.txt
RUN pip install -r requirements.txt

COPY app app
COPY rpdocker rpdocker
COPY tamari.py config.py secretkeys.py version.py boot.sh ./
RUN chmod a+x boot.sh

ENV FLASK_APP tamari.py

EXPOSE 4888
ENTRYPOINT ["./boot.sh"]

FROM python:3.12-slim

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY attacks ./attacks
COPY .env.example .

RUN useradd --create-home nova && mkdir -p data docs/evidence && chown -R nova data docs
USER nova

# Secure mode by default. Vulnerable mode refuses to bind to anything but 127.0.0.1,
# so it cannot be published from a container.
ENV SECURITY_MODE=secure HOST=0.0.0.0
EXPOSE 8000
CMD ["python", "-m", "app.main"]

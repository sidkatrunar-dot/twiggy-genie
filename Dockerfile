FROM python:3.13-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --create-home twiggy && chown -R twiggy /srv
USER twiggy
CMD ["python", "-m", "app"]

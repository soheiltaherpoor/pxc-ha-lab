FROM python:3.12-slim
RUN pip install --no-cache-dir pymysql==1.1.1
COPY pxc_check.py /app/pxc_check.py
USER nobody
CMD ["python", "/app/pxc_check.py"]

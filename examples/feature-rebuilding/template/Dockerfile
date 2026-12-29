
COPY app/ /app/
COPY setup/ /tmp/setup/
RUN bash /tmp/setup/setup.sh && rm -r /tmp/setup
RUN git init -q && git add -A && git -c user.name=start -c user.email=start@example.com commit -qm "Start"

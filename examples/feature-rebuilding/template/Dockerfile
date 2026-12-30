
COPY app/ /app/
# Otherwise the dates would show which files the designer has edited.
RUN find /app -exec touch -h -d 2000-01-01 {} +
COPY setup/ /tmp/setup/
RUN bash /tmp/setup/setup.sh && rm -r /tmp/setup
RUN git init -q && git add -A && git -c user.name=start -c user.email=start@example.com commit -qm "Start"

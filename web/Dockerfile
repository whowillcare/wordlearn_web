FROM nginx:1.27-alpine

RUN rm -f /etc/nginx/conf.d/default.conf
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY dist/ /usr/share/nginx/html/
RUN mkdir -p /etc/nginx/snippets \
  && if [ -f /usr/share/nginx/html/.firebase-auth-proxy.conf ]; then \
       mv /usr/share/nginx/html/.firebase-auth-proxy.conf /etc/nginx/snippets/firebase-auth-proxy.conf; \
     else \
       touch /etc/nginx/snippets/firebase-auth-proxy.conf; \
     fi

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8080/healthz >/dev/null || exit 1

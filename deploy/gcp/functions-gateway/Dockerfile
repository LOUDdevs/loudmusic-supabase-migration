FROM nginx:1.27-alpine
# Rendered by the official image's envsubst step at start-up (PORT from Cloud Run, UPSTREAM from deploy.sh).
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY cors.inc /etc/nginx/snippets/cors.inc

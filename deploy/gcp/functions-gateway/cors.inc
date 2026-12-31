# Browser-facing paths: only the real front-end origins get CORS headers; any other browser Origin is
# refused outright. (The upstream gateway reflects every Origin, so its own CORS headers are hidden.)
if ($origin_ok = 0) { return 403 '{"error":"origin_not_allowed"}'; }
proxy_hide_header Access-Control-Allow-Origin;
proxy_hide_header Access-Control-Allow-Methods;
proxy_hide_header Access-Control-Allow-Headers;
proxy_hide_header Access-Control-Allow-Credentials;
proxy_hide_header Access-Control-Max-Age;
add_header Access-Control-Allow-Origin $cors_origin always;
add_header Access-Control-Allow-Methods "GET, POST, OPTIONS" always;
add_header Access-Control-Allow-Headers "apikey, authorization, content-type, x-client-info, x-supabase-api-version, x-upsert, cache-control, accept, accept-profile, content-profile, prefer, range, x-retry-count" always;
add_header Access-Control-Expose-Headers "content-range, content-length" always;
add_header Access-Control-Max-Age 600 always;
add_header Vary Origin always;
if ($request_method = OPTIONS) { return 204; }
proxy_http_version 1.1;
proxy_set_header Connection "";
proxy_set_header Host $host;
proxy_set_header X-Forwarded-For $http_x_forwarded_for;
proxy_set_header X-Forwarded-Proto https;
proxy_connect_timeout 5s;
proxy_read_timeout 60s;

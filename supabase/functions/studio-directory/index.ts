import { serve } from 'https://deno.land/std@0.168.0/http/server.ts'
import { createClient } from 'https://esm.sh/@supabase/supabase-js@2'

const corsHeaders = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'authorization, x-client-info, apikey, content-type',
}

const publicReadCacheControl = 'public, max-age=60, stale-while-revalidate=300'

// Keep public reads narrow: omit photos/contact_data, search_vector, and internal status fields.
const STUDIO_PUBLIC_FIELDS = 'id,slug,name,address,city,state,zip,phone,email,website,description,genres,moods,lat,lng,google_place_id,rating,review_count,price_level,hours,amenities,equipment,social_urls,created_at,updated_at'

function isPublicCacheableRequest(req: Request): boolean {
  const anonKey = Deno.env.get('SUPABASE_ANON_KEY') ?? ''
  const authorization = req.headers.get('Authorization') ?? ''
  const apikey = req.headers.get('apikey') ?? ''
  const isPublishableAuthorization = authorization.startsWith('Bearer sb_publishable_')
  const isServiceApiKey = apikey.startsWith('sb_secret_') || /^eyJ[^.]+\.[^.]+\.[^.]+$/.test(apikey) && (() => {
    try {
      const payload = JSON.parse(atob(apikey.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')))
      return payload.role === 'service_role'
    } catch (_) { return false }
  })()
  const isAnonymousAuthorization = !authorization || authorization === anonKey || authorization === `Bearer ${anonKey}` || isPublishableAuthorization
  return isAnonymousAuthorization && !isServiceApiKey
}

function jsonResponse(body: unknown, status = 200, cachePublicRead = false) {
  const headers: Record<string, string> = { ...corsHeaders, 'Content-Type': 'application/json' }
  if (cachePublicRead && status >= 200 && status < 300) {
    headers['Cache-Control'] = publicReadCacheControl
    headers['Vary'] = 'Authorization, apikey'
  } else {
    headers['Cache-Control'] = 'no-store'
  }
  return new Response(JSON.stringify(body), {
    status,
    headers,
  })
}

function parseNumber(value: string | null, fallback?: number): number | null {
  if (value === null || value === '') return fallback ?? null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

function boundedLimit(value: string | null, fallback: number, maximum = 100): number {
  const parsed = parseNumber(value, fallback) ?? fallback
  return Math.min(Math.max(Math.trunc(parsed), 1), maximum)
}

// Zero-based offset; clamping bounds database work while preserving the first-page default.
function boundedOffset(value: string | null, maximum = 10000): number {
  const parsed = parseNumber(value, 0) ?? 0
  return Math.min(Math.max(Math.trunc(parsed), 0), maximum)
}

function distanceMiles(lat1: number, lng1: number, lat2: number, lng2: number): number {
  const toRad = (degrees: number) => degrees * Math.PI / 180
  const earthRadiusMiles = 3958.7613
  const dLat = toRad(lat2 - lat1)
  const dLng = toRad(lng2 - lng1)
  const a = Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2
  return 2 * earthRadiusMiles * Math.asin(Math.sqrt(a))
}

serve(async (req) => {
  if (req.method === 'OPTIONS') {
    return new Response('ok', { headers: corsHeaders })
  }

  const supabase = createClient(
    Deno.env.get('SUPABASE_URL')!,
    Deno.env.get('SUPABASE_ANON_KEY')!,
    { global: { headers: { Authorization: req.headers.get('Authorization') ?? '' } } }
  )

  try {
    const url = new URL(req.url)
    const path = url.pathname.replace(/^\/studio-directory/, '') || '/'

    if (path === '/api/studios') {
      const limit = boundedLimit(url.searchParams.get('limit'), 100)
      const offset = boundedOffset(url.searchParams.get('offset'))
      const { data, error } = await supabase
        .from('studios')
        .select(STUDIO_PUBLIC_FIELDS)
        .order('id')
        .range(offset, offset + limit - 1)
      if (error) throw error
      return jsonResponse({ success: true, data }, 200, isPublicCacheableRequest(req))
    }

    if (path.match(/^\/api\/studio\/[^\/]+$/)) {
      const slug = path.split('/').pop()
      const { data, error } = await supabase
        .from('studios')
        .select(STUDIO_PUBLIC_FIELDS)
        .eq('slug', slug)
        .single()
      if (error) throw error
      return jsonResponse(data, 200, isPublicCacheableRequest(req))
    }

    if (path === '/api/search') {
      const q = url.searchParams.get('q') || ''
      const limit = boundedLimit(url.searchParams.get('limit'), 50)
      const offset = boundedOffset(url.searchParams.get('offset'))
      const { data, error } = await supabase
        .from('studios')
        .select(STUDIO_PUBLIC_FIELDS)
        .ilike('name', `%${q}%`)
        .range(offset, offset + limit - 1)
      if (error) throw error
      return jsonResponse({ success: true, data }, 200, isPublicCacheableRequest(req))
    }

    if (path === '/api/nearby') {
      const lat = parseNumber(url.searchParams.get('lat'))
      const lng = parseNumber(url.searchParams.get('lng'))
      const radius = parseNumber(url.searchParams.get('radius'), 25)
      const limit = boundedLimit(url.searchParams.get('limit'), 50)

      if (lat === null || lng === null || radius === null || radius <= 0) {
        return jsonResponse({ detail: 'lat, lng, and positive radius are required' }, 400)
      }

      const latDelta = radius / 69
      const lngDelta = radius / (Math.max(Math.cos(lat * Math.PI / 180), 0.01) * 69)

      const { data, error } = await supabase
        .from('studios')
        .select(STUDIO_PUBLIC_FIELDS)
        .not('lat', 'is', null)
        .not('lng', 'is', null)
        .gte('lat', lat - latDelta)
        .lte('lat', lat + latDelta)
        .gte('lng', lng - lngDelta)
        .lte('lng', lng + lngDelta)
        .range(0, 499)

      if (error) throw error

      const nearby = (data ?? [])
        .map((studio) => ({
          ...studio,
          distance_miles: Number(distanceMiles(lat, lng, Number(studio.lat), Number(studio.lng)).toFixed(2)),
        }))
        .filter((studio) => studio.distance_miles <= radius)
        .sort((a, b) => a.distance_miles - b.distance_miles)
        .slice(0, limit)

      return jsonResponse({ success: true, data: nearby }, 200, true)
    }

    return jsonResponse({ detail: 'Not Found' }, 404)
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err)
    return jsonResponse({ detail: message }, 500)
  }
})

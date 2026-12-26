export interface EvalRider {
  id: string
  token: string
  capacity: number
}

export interface EvalActor {
  id: string
  token: string
}

export interface EvalActorsResponse {
  riders: EvalRider[]
  restaurants: EvalActor[]
  customers: EvalActor[]
}

export interface OrderResponse {
  id: string
  customer_id: string
  restaurant_id: string
  rider_id: string | null
  status: string
  payment_status: string
  items: { name: string; quantity: number; unit_price: number }[]
  total: number
  currency: string
  pickup: { lat: number; lng: number }
  dropoff: { lat: number; lng: number }
  surge_multiplier: number
  eta_seconds: number | null
  created_at: string
  updated_at: string
}

export interface RiderOffer {
  offer_id: string
  order_id: string
}

export interface ApiErrorPayload {
  error?: {
    code?: string
    message?: string
    details?: Record<string, unknown>
    request_id?: string
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, init)
  const text = await res.text()
  const json = text ? (JSON.parse(text) as unknown) : null

  if (!res.ok) {
    const errPayload = json as ApiErrorPayload | null
    const code = errPayload?.error?.code ?? `HTTP_${res.status}`
    const msg = errPayload?.error?.message ?? res.statusText
    throw new Error(`${code}: ${msg}`)
  }
  return json as T
}

export async function checkHealth(): Promise<{ status: string; redis: string; eval_mode: boolean }> {
  return request('/health')
}

export async function createEvalActors(params: {
  riders: number
  restaurants: number
  customers: number
  lat: number
  lng: number
  rider_capacity: number
}): Promise<EvalActorsResponse> {
  return request('/api/eval/actors', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      riders: params.riders,
      restaurants: params.restaurants,
      customers: params.customers,
      near: { lat: params.lat, lng: params.lng },
      rider_capacity: params.rider_capacity,
    }),
  })
}

export async function createOrder(
  token: string,
  idempotencyKey: string,
  body: {
    restaurant_id: string
    items: { name: string; quantity: number; unit_price: number }[]
    dropoff: { lat: number; lng: number }
  },
): Promise<OrderResponse> {
  return request('/api/orders', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
      'Idempotency-Key': idempotencyKey,
    },
    body: JSON.stringify(body),
  })
}

export async function getOrder(token: string, orderId: string): Promise<OrderResponse> {
  return request(`/api/orders/${orderId}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
}

export async function updateOrderStatus(
  token: string,
  orderId: string,
  status: string,
): Promise<OrderResponse> {
  return request(`/api/orders/${orderId}/status`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ status }),
  })
}

export async function signAndSendPaymentWebhook(
  orderId: string,
  amount: number,
  secret: string,
): Promise<{ status: string; event_id: string; payment_status?: string }> {
  const payload = JSON.stringify({
    id: `ui_evt_${crypto.randomUUID().slice(0, 12)}`,
    type: 'payment.succeeded',
    data: { order_id: orderId, amount },
  })
  const ts = Math.floor(Date.now() / 1000)
  const enc = new TextEncoder()
  const key = await crypto.subtle.importKey(
    'raw',
    enc.encode(secret),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  )
  const sigBuf = await crypto.subtle.sign('HMAC', key, enc.encode(`${ts}.${payload}`))
  const sigHex = Array.from(new Uint8Array(sigBuf))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('')

  return request('/api/payments/webhook', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Signature': `t=${ts},v1=${sigHex}`,
    },
    body: payload,
  })
}

export async function sendRiderLocation(
  token: string,
  riderId: string,
  lat: number,
  lng: number,
): Promise<{ rider_id: string; lat: number; lng: number; notified_orders: number }> {
  return request(`/api/riders/${riderId}/location`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ lat, lng }),
  })
}

export async function getRiderOffers(
  token: string,
  riderId: string,
): Promise<{ offers: RiderOffer[] }> {
  return request(`/api/riders/${riderId}/offers`, {
    headers: { Authorization: `Bearer ${token}` },
  })
}

export async function acceptRiderOffer(
  token: string,
  riderId: string,
  offerId: string,
): Promise<{ offer_id: string; order_id: string; rider_id: string; status: string; is_batched: boolean; eta_seconds: number | null }> {
  return request(`/api/riders/${riderId}/offers/${offerId}/accept`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}` },
  })
}

export async function rejectRiderOffer(
  token: string,
  riderId: string,
  offerId: string,
): Promise<{ offer_id: string; order_id: string; status: string }> {
  return request(`/api/riders/${riderId}/offers/${offerId}/reject`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}` },
  })
}

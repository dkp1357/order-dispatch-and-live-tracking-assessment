import { useEffect, useRef, useState } from 'react'
import {
  acceptRiderOffer,
  checkHealth,
  createEvalActors,
  createOrder,
  type EvalActorsResponse,
  getOrder,
  getRiderOffers,
  type OrderResponse,
  rejectRiderOffer,
  type RiderOffer,
  sendRiderLocation,
  signAndSendPaymentWebhook,
  updateOrderStatus,
} from './api'

type Tab = 'actors' | 'orders' | 'riders' | 'track'

interface TrackEvent {
  id: number
  ts: string
  event: string
  data: Record<string, unknown>
}

const ORDER_STATUSES = ['PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED']

function statusTone(status: string): string {
  if (status === 'DELIVERED' || status === 'PAID') return 'ok'
  if (status === 'CANCELLED' || status === 'FAILED') return 'err'
  if (status === 'PENDING' || status === 'READY') return 'warn'
  return ''
}

function shortId(id: string): string {
  return id.length > 13 ? `${id.slice(0, 8)}…${id.slice(-4)}` : id
}

export function App() {
  const [tab, setTab] = useState<Tab>('actors')
  const [health, setHealth] = useState<{ status: string; redis: string; eval_mode: boolean } | null>(null)
  const [banner, setBanner] = useState<{ type: 'ok' | 'err'; text: string } | null>(null)

  // Actors
  const [actors, setActors] = useState<EvalActorsResponse>({ riders: [], restaurants: [], customers: [] })
  const [riderCount, setRiderCount] = useState(3)
  const [restCount, setRestCount] = useState(1)
  const [custCount, setCustCount] = useState(1)
  const [nearLat, setNearLat] = useState(12.9716)
  const [nearLng, setNearLng] = useState(77.5946)
  const [riderCapacity, setRiderCapacity] = useState(2)
  const [busy, setBusy] = useState(false)

  // Orders
  const [selectedCustIdx, setSelectedCustIdx] = useState(0)
  const [selectedRestIdx, setSelectedRestIdx] = useState(0)
  const [itemName, setItemName] = useState('Biryani')
  const [itemQty, setItemQty] = useState(1)
  const [itemPrice, setItemPrice] = useState(250)
  const [dropoffLat, setDropoffLat] = useState(12.9805)
  const [dropoffLng, setDropoffLng] = useState(77.6062)
  const [idempKey, setIdempKey] = useState(() => `ui-${crypto.randomUUID().slice(0, 8)}`)
  const [webhookSecret, setWebhookSecret] = useState('whsec_aiopen_r2_test')
  const [activeOrder, setActiveOrder] = useState<OrderResponse | null>(null)
  const [orderLookupId, setOrderLookupId] = useState('')
  const [orderRole, setOrderRole] = useState<'customer' | 'restaurant' | 'rider'>('restaurant')

  // Riders
  const [selectedRiderIdx, setSelectedRiderIdx] = useState(0)
  const [pingLat, setPingLat] = useState(12.9716)
  const [pingLng, setPingLng] = useState(77.5946)
  const [offers, setOffers] = useState<RiderOffer[]>([])

  // Live Tracking (SSE via fetch)
  const [trackOrderId, setTrackOrderId] = useState('')
  const [trackConnected, setTrackConnected] = useState(false)
  const [trackEvents, setTrackEvents] = useState<TrackEvent[]>([])
  const [latestTrack, setLatestTrack] = useState<Record<string, unknown> | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const eventSeq = useRef(0)

  useEffect(() => {
    checkHealth()
      .then(setHealth)
      .catch(() => setHealth({ status: 'down', redis: 'down', eval_mode: false }))
    return () => {
      abortRef.current?.abort()
    }
  }, [])

  const notify = (type: 'ok' | 'err', text: string) => setBanner({ type, text })

  const activeCustomer = actors.customers[selectedCustIdx]
  const activeRestaurant = actors.restaurants[selectedRestIdx]
  const activeRider = actors.riders[selectedRiderIdx]

  const currentRoleToken = (): string | null => {
    if (orderRole === 'customer') return activeCustomer?.token ?? null
    if (orderRole === 'restaurant') return activeRestaurant?.token ?? null
    return activeRider?.token ?? null
  }

  const handleSeedActors = async () => {
    setBusy(true)
    setBanner(null)
    try {
      const res = await createEvalActors({
        riders: riderCount,
        restaurants: restCount,
        customers: custCount,
        lat: nearLat,
        lng: nearLng,
        rider_capacity: riderCapacity,
      })
      setActors(res)
      setSelectedCustIdx(0)
      setSelectedRestIdx(0)
      setSelectedRiderIdx(0)
      notify('ok', `Created ${res.riders.length} riders, ${res.restaurants.length} restaurants, ${res.customers.length} customers.`)
    } catch (e) {
      notify('err', e instanceof Error ? e.message : 'Failed to create actors')
    } finally {
      setBusy(false)
    }
  }

  const handleCreateOrder = async () => {
    if (!activeCustomer || !activeRestaurant) {
      notify('err', 'Create actors first on the Actors tab.')
      return
    }
    setBusy(true)
    setBanner(null)
    try {
      const order = await createOrder(activeCustomer.token, idempKey, {
        restaurant_id: activeRestaurant.id,
        items: [{ name: itemName, quantity: itemQty, unit_price: itemPrice }],
        dropoff: { lat: dropoffLat, lng: dropoffLng },
      })
      setActiveOrder(order)
      setOrderLookupId(order.id)
      setTrackOrderId(order.id)
      notify('ok', `Order ${shortId(order.id)} created (${order.status}, total ${order.total}).`)
    } catch (e) {
      notify('err', e instanceof Error ? e.message : 'Order creation failed')
    } finally {
      setBusy(false)
    }
  }

  const handleRefreshOrder = async () => {
    const token = activeCustomer?.token ?? activeRestaurant?.token ?? activeRider?.token
    if (!token || !orderLookupId.trim()) {
      notify('err', 'Provide an order ID and ensure at least one actor exists.')
      return
    }
    setBusy(true)
    setBanner(null)
    try {
      const order = await getOrder(token, orderLookupId.trim())
      setActiveOrder(order)
      setTrackOrderId(order.id)
    } catch (e) {
      notify('err', e instanceof Error ? e.message : 'Failed to fetch order')
    } finally {
      setBusy(false)
    }
  }

  const handlePayOrder = async () => {
    if (!activeOrder) return
    setBusy(true)
    setBanner(null)
    try {
      const wh = await signAndSendPaymentWebhook(activeOrder.id, activeOrder.total, webhookSecret)
      const token = activeCustomer?.token ?? activeRestaurant?.token
      if (token) {
        setActiveOrder(await getOrder(token, activeOrder.id))
      }
      notify('ok', `Webhook ${wh.status} (event ${wh.event_id}).`)
    } catch (e) {
      notify('err', e instanceof Error ? e.message : 'Payment webhook failed')
    } finally {
      setBusy(false)
    }
  }

  const handleTransition = async (status: string) => {
    if (!activeOrder) return
    const token = currentRoleToken()
    if (!token) {
      notify('err', `No token available for role '${orderRole}'.`)
      return
    }
    setBusy(true)
    setBanner(null)
    try {
      const updated = await updateOrderStatus(token, activeOrder.id, status)
      setActiveOrder(updated)
      notify('ok', `Order transitioned to ${updated.status}.`)
    } catch (e) {
      notify('err', e instanceof Error ? e.message : 'Transition rejected')
    } finally {
      setBusy(false)
    }
  }

  const handleSendPing = async (dLat = 0, dLng = 0) => {
    if (!activeRider) {
      notify('err', 'Create riders first on the Actors tab.')
      return
    }
    const nextLat = Number((pingLat + dLat).toFixed(6))
    const nextLng = Number((pingLng + dLng).toFixed(6))
    setPingLat(nextLat)
    setPingLng(nextLng)
    setBusy(true)
    setBanner(null)
    try {
      const res = await sendRiderLocation(activeRider.token, activeRider.id, nextLat, nextLng)
      notify('ok', `Location ping sent (${res.lat}, ${res.lng}); notified ${res.notified_orders} active order(s).`)
    } catch (e) {
      notify('err', e instanceof Error ? e.message : 'Location ping failed')
    } finally {
      setBusy(false)
    }
  }

  const handleFetchOffers = async () => {
    if (!activeRider) {
      notify('err', 'Create riders first on the Actors tab.')
      return
    }
    setBusy(true)
    setBanner(null)
    try {
      const res = await getRiderOffers(activeRider.token, activeRider.id)
      setOffers(res.offers)
      notify('ok', `Loaded ${res.offers.length} pending offer(s) for rider.`)
    } catch (e) {
      notify('err', e instanceof Error ? e.message : 'Failed to load offers')
    } finally {
      setBusy(false)
    }
  }

  const handleOfferAction = async (offerId: string, action: 'accept' | 'reject') => {
    if (!activeRider) return
    setBusy(true)
    setBanner(null)
    try {
      if (action === 'accept') {
        const res = await acceptRiderOffer(activeRider.token, activeRider.id, offerId)
        notify('ok', `Offer accepted. Order ${shortId(res.order_id)} assigned (ETA ${res.eta_seconds ?? '—'}s).`)
      } else {
        await rejectRiderOffer(activeRider.token, activeRider.id, offerId)
        notify('ok', `Offer rejected and order re-queued.`)
      }
      const refreshed = await getRiderOffers(activeRider.token, activeRider.id)
      setOffers(refreshed.offers)
    } catch (e) {
      notify('err', e instanceof Error ? e.message : `Offer ${action} failed`)
    } finally {
      setBusy(false)
    }
  }

  const disconnectTrack = () => {
    abortRef.current?.abort()
    abortRef.current = null
    setTrackConnected(false)
  }

  const connectTrack = async () => {
    const token = activeCustomer?.token ?? activeRestaurant?.token ?? activeRider?.token
    if (!token || !trackOrderId.trim()) {
      notify('err', 'Enter an order ID and create actors before subscribing.')
      return
    }
    disconnectTrack()
    const controller = new AbortController()
    abortRef.current = controller
    setTrackEvents([])
    setBanner(null)

    try {
      const res = await fetch(`/api/orders/${trackOrderId.trim()}/track`, {
        headers: { Authorization: `Bearer ${token}` },
        signal: controller.signal,
      })
      if (!res.ok || !res.body) {
        throw new Error(`HTTP_${res.status}: Could not open tracking stream`)
      }
      setTrackConnected(true)
      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''

      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        const blocks = buffer.split('\n\n')
        buffer = blocks.pop() ?? ''

        for (const block of blocks) {
          const lines = block.split('\n').filter((l) => !l.startsWith(':'))
          if (lines.length === 0) continue
          let evName = 'message'
          let dataRaw = ''
          for (const line of lines) {
            if (line.startsWith('event:')) evName = line.slice(6).trim()
            if (line.startsWith('data:')) dataRaw += line.slice(5).trim()
          }
          if (!dataRaw) continue
          try {
            const parsed = JSON.parse(dataRaw) as Record<string, unknown>
            setLatestTrack(parsed)
            eventSeq.current += 1
            setTrackEvents((prev) => [
              { id: eventSeq.current, ts: new Date().toLocaleTimeString(), event: evName, data: parsed },
              ...prev.slice(0, 49),
            ])
          } catch {
            // ignore non-JSON chunks
          }
        }
      }
    } catch (e) {
      if ((e as Error).name !== 'AbortError') {
        notify('err', e instanceof Error ? e.message : 'Stream disconnected')
      }
    } finally {
      setTrackConnected(false)
    }
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div style={{ display: 'flex', alignItems: 'center', gap: 20, height: '100%' }}>
          <span className="topbar-brand">Tomato Dispatch</span>
          <nav className="tabs" aria-label="Primary navigation">
            <button className={`tab-btn ${tab === 'actors' ? 'active' : ''}`} onClick={() => setTab('actors')}>
              Actors
            </button>
            <button className={`tab-btn ${tab === 'orders' ? 'active' : ''}`} onClick={() => setTab('orders')}>
              Orders
            </button>
            <button className={`tab-btn ${tab === 'riders' ? 'active' : ''}`} onClick={() => setTab('riders')}>
              Riders
            </button>
            <button className={`tab-btn ${tab === 'track' ? 'active' : ''}`} onClick={() => setTab('track')}>
              Live Tracking
            </button>
          </nav>
        </div>
        <div className="health-status mono">
          <span className={`status-dot ${health?.status === 'ok' ? 'ok' : health ? 'err' : ''}`} />
          <span>
            API: {health ? health.status : 'checking'} · Redis: {health ? health.redis : '—'}
          </span>
        </div>
      </header>

      <main className="main-container">
        {banner && (
          <div className={`alert ${banner.type === 'err' ? 'alert-err' : 'alert-ok'}`} role="status">
            {banner.text}
          </div>
        )}

        {tab === 'actors' && (
          <>
            <section className="section">
              <div className="section-header">
                <h2 className="section-title">Bootstrap eval actors</h2>
                <button className="btn btn-primary" disabled={busy} onClick={handleSeedActors}>
                  Create actors
                </button>
              </div>
              <div className="grid-4">
                <div className="field">
                  <label htmlFor="riderCount">Riders</label>
                  <input id="riderCount" type="number" min={1} max={100} value={riderCount} onChange={(e) => setRiderCount(Number(e.target.value))} />
                </div>
                <div className="field">
                  <label htmlFor="restCount">Restaurants</label>
                  <input id="restCount" type="number" min={1} max={50} value={restCount} onChange={(e) => setRestCount(Number(e.target.value))} />
                </div>
                <div className="field">
                  <label htmlFor="custCount">Customers</label>
                  <input id="custCount" type="number" min={1} max={50} value={custCount} onChange={(e) => setCustCount(Number(e.target.value))} />
                </div>
                <div className="field">
                  <label htmlFor="riderCap">Rider capacity</label>
                  <input id="riderCap" type="number" min={1} max={10} value={riderCapacity} onChange={(e) => setRiderCapacity(Number(e.target.value))} />
                </div>
                <div className="field">
                  <label htmlFor="nearLat">Near latitude</label>
                  <input id="nearLat" type="number" step="0.0001" value={nearLat} onChange={(e) => setNearLat(Number(e.target.value))} />
                </div>
                <div className="field">
                  <label htmlFor="nearLng">Near longitude</label>
                  <input id="nearLng" type="number" step="0.0001" value={nearLng} onChange={(e) => setNearLng(Number(e.target.value))} />
                </div>
              </div>
            </section>

            <section className="section">
              <div className="section-header">
                <h2 className="section-title">Active actors</h2>
              </div>
              {actors.riders.length === 0 && actors.restaurants.length === 0 && actors.customers.length === 0 ? (
                <div className="empty-state">No actors created yet. Use the form above to call POST /api/eval/actors.</div>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Role</th>
                        <th>ID</th>
                        <th>Capacity</th>
                        <th>Token prefix</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody className="mono">
                      {actors.riders.map((r, i) => (
                        <tr key={r.id}>
                          <td>rider #{i + 1}</td>
                          <td>{r.id}</td>
                          <td>{r.capacity}</td>
                          <td>{r.token.slice(0, 18)}…</td>
                          <td>
                            <button className="btn btn-sm" onClick={() => navigator.clipboard.writeText(r.token)}>
                              Copy token
                            </button>
                          </td>
                        </tr>
                      ))}
                      {actors.restaurants.map((r, i) => (
                        <tr key={r.id}>
                          <td>restaurant #{i + 1}</td>
                          <td>{r.id}</td>
                          <td>—</td>
                          <td>{r.token.slice(0, 18)}…</td>
                          <td>
                            <button className="btn btn-sm" onClick={() => navigator.clipboard.writeText(r.token)}>
                              Copy token
                            </button>
                          </td>
                        </tr>
                      ))}
                      {actors.customers.map((c, i) => (
                        <tr key={c.id}>
                          <td>customer #{i + 1}</td>
                          <td>{c.id}</td>
                          <td>—</td>
                          <td>{c.token.slice(0, 18)}…</td>
                          <td>
                            <button className="btn btn-sm" onClick={() => navigator.clipboard.writeText(c.token)}>
                              Copy token
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </>
        )}

        {tab === 'orders' && (
          <div className="grid-2">
            <section className="section">
              <div className="section-header">
                <h2 className="section-title">Create order</h2>
                <button className="btn btn-sm" onClick={() => setIdempKey(`ui-${crypto.randomUUID().slice(0, 8)}`)}>
                  New key
                </button>
              </div>
              <div className="grid-2">
                <div className="field">
                  <label htmlFor="custSel">Customer</label>
                  <select id="custSel" value={selectedCustIdx} onChange={(e) => setSelectedCustIdx(Number(e.target.value))}>
                    {actors.customers.map((c, i) => (
                      <option key={c.id} value={i}>customer #{i + 1} ({shortId(c.id)})</option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="restSel">Restaurant</label>
                  <select id="restSel" value={selectedRestIdx} onChange={(e) => setSelectedRestIdx(Number(e.target.value))}>
                    {actors.restaurants.map((r, i) => (
                      <option key={r.id} value={i}>restaurant #{i + 1} ({shortId(r.id)})</option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="itemName">Item</label>
                  <input id="itemName" value={itemName} onChange={(e) => setItemName(e.target.value)} />
                </div>
                <div className="field">
                  <label htmlFor="idempKey">Idempotency-Key</label>
                  <input id="idempKey" className="mono" value={idempKey} onChange={(e) => setIdempKey(e.target.value)} />
                </div>
                <div className="field">
                  <label htmlFor="itemQty">Quantity</label>
                  <input id="itemQty" type="number" min={1} value={itemQty} onChange={(e) => setItemQty(Number(e.target.value))} />
                </div>
                <div className="field">
                  <label htmlFor="itemPrice">Unit price</label>
                  <input id="itemPrice" type="number" min={0} step="0.01" value={itemPrice} onChange={(e) => setItemPrice(Number(e.target.value))} />
                </div>
                <div className="field">
                  <label htmlFor="dropLat">Dropoff latitude</label>
                  <input id="dropLat" type="number" step="0.0001" value={dropoffLat} onChange={(e) => setDropoffLat(Number(e.target.value))} />
                </div>
                <div className="field">
                  <label htmlFor="dropLng">Dropoff longitude</label>
                  <input id="dropLng" type="number" step="0.0001" value={dropoffLng} onChange={(e) => setDropoffLng(Number(e.target.value))} />
                </div>
              </div>
              <div className="btn-row" style={{ marginTop: 14 }}>
                <button className="btn btn-primary" disabled={busy} onClick={handleCreateOrder}>
                  Place order
                </button>
              </div>
            </section>

            <section className="section">
              <div className="section-header">
                <h2 className="section-title">Inspect and transition</h2>
                <button className="btn btn-sm" disabled={busy} onClick={handleRefreshOrder}>
                  Refresh
                </button>
              </div>
              <div className="grid-2" style={{ marginBottom: 14 }}>
                <div className="field">
                  <label htmlFor="lookupId">Order ID</label>
                  <input id="lookupId" className="mono" value={orderLookupId} onChange={(e) => setOrderLookupId(e.target.value)} placeholder="uuid" />
                </div>
                <div className="field">
                  <label htmlFor="whSecret">Webhook secret</label>
                  <input id="whSecret" className="mono" value={webhookSecret} onChange={(e) => setWebhookSecret(e.target.value)} />
                </div>
              </div>

              {!activeOrder ? (
                <div className="empty-state">No order loaded. Place an order or enter an order ID and click Refresh.</div>
              ) : (
                <>
                  <div className="kv-list mono" style={{ marginBottom: 14 }}>
                    <div className="kv-key">ID</div>
                    <div className="kv-val">{activeOrder.id}</div>
                    <div className="kv-key">Status</div>
                    <div className={`kv-val status-tag ${statusTone(activeOrder.status)}`}>{activeOrder.status}</div>
                    <div className="kv-key">Payment</div>
                    <div className={`kv-val status-tag ${statusTone(activeOrder.payment_status)}`}>{activeOrder.payment_status}</div>
                    <div className="kv-key">Total</div>
                    <div className="kv-val">{activeOrder.total.toFixed(2)} {activeOrder.currency}</div>
                    <div className="kv-key">Rider</div>
                    <div className="kv-val">{activeOrder.rider_id ?? 'unassigned'}</div>
                    <div className="kv-key">ETA</div>
                    <div className="kv-val">{activeOrder.eta_seconds !== null ? `${activeOrder.eta_seconds}s` : '—'}</div>
                    <div className="kv-key">Surge multiplier</div>
                    <div className="kv-val">{activeOrder.surge_multiplier.toFixed(2)}x</div>
                  </div>

                  <div className="btn-row" style={{ marginBottom: 12 }}>
                    <button className="btn btn-primary" disabled={busy || activeOrder.payment_status === 'PAID'} onClick={handlePayOrder}>
                      Send signed payment webhook
                    </button>
                    <select
                      aria-label="Acting role"
                      value={orderRole}
                      onChange={(e) => setOrderRole(e.target.value as 'customer' | 'restaurant' | 'rider')}
                      style={{ height: 32, padding: '0 8px', border: '1px solid var(--border)', borderRadius: 'var(--radius)' }}
                    >
                      <option value="restaurant">Act as restaurant</option>
                      <option value="customer">Act as customer</option>
                      <option value="rider">Act as rider</option>
                    </select>
                  </div>

                  <div className="btn-row">
                    {ORDER_STATUSES.map((st) => (
                      <button key={st} className="btn btn-sm" disabled={busy} onClick={() => handleTransition(st)}>
                        {st}
                      </button>
                    ))}
                  </div>
                </>
              )}
            </section>
          </div>
        )}

        {tab === 'riders' && (
          <div className="grid-2">
            <section className="section">
              <div className="section-header">
                <h2 className="section-title">Location ping</h2>
              </div>
              <div className="grid-3">
                <div className="field">
                  <label htmlFor="riderSel">Rider</label>
                  <select id="riderSel" value={selectedRiderIdx} onChange={(e) => setSelectedRiderIdx(Number(e.target.value))}>
                    {actors.riders.map((r, i) => (
                      <option key={r.id} value={i}>rider #{i + 1} ({shortId(r.id)})</option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="pingLat">Latitude</label>
                  <input id="pingLat" type="number" step="0.0005" value={pingLat} onChange={(e) => setPingLat(Number(e.target.value))} />
                </div>
                <div className="field">
                  <label htmlFor="pingLng">Longitude</label>
                  <input id="pingLng" type="number" step="0.0005" value={pingLng} onChange={(e) => setPingLng(Number(e.target.value))} />
                </div>
              </div>
              <div className="btn-row" style={{ marginTop: 14 }}>
                <button className="btn btn-primary" disabled={busy} onClick={() => handleSendPing(0, 0)}>
                  Send ping
                </button>
                <button className="btn" disabled={busy} onClick={() => handleSendPing(0.001, 0)}>
                  Move north (+0.001)
                </button>
                <button className="btn" disabled={busy} onClick={() => handleSendPing(0, 0.001)}>
                  Move east (+0.001)
                </button>
              </div>
            </section>

            <section className="section">
              <div className="section-header">
                <h2 className="section-title">Pending offers</h2>
                <button className="btn btn-sm" disabled={busy} onClick={handleFetchOffers}>
                  Refresh offers
                </button>
              </div>
              {offers.length === 0 ? (
                <div className="empty-state">No pending offers. Ensure an order is READY and the dispatch worker is running.</div>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Offer ID</th>
                        <th>Order ID</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody className="mono">
                      {offers.map((o) => (
                        <tr key={o.offer_id}>
                          <td>{shortId(o.offer_id)}</td>
                          <td>{shortId(o.order_id)}</td>
                          <td>
                            <div className="btn-row">
                              <button className="btn btn-sm btn-primary" disabled={busy} onClick={() => handleOfferAction(o.offer_id, 'accept')}>
                                Accept
                              </button>
                              <button className="btn btn-sm" disabled={busy} onClick={() => handleOfferAction(o.offer_id, 'reject')}>
                                Reject
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>
        )}

        {tab === 'track' && (
          <>
            <section className="section">
              <div className="section-header">
                <h2 className="section-title">Order SSE stream</h2>
                <span className={`status-tag ${trackConnected ? 'ok' : ''}`}>
                  {trackConnected ? 'connected' : 'disconnected'}
                </span>
              </div>
              <div className="btn-row">
                <input
                  aria-label="Order ID to track"
                  className="mono"
                  value={trackOrderId}
                  onChange={(e) => setTrackOrderId(e.target.value)}
                  placeholder="order uuid"
                  style={{ width: 320, height: 32, padding: '0 8px', border: '1px solid var(--border)', borderRadius: 'var(--radius)' }}
                />
                {!trackConnected ? (
                  <button className="btn btn-primary" onClick={connectTrack}>
                    Subscribe
                  </button>
                ) : (
                  <button className="btn" onClick={disconnectTrack}>
                    Disconnect
                  </button>
                )}
              </div>

              {latestTrack && (
                <div className="kv-list mono" style={{ marginTop: 14 }}>
                  <div className="kv-key">Order ID</div>
                  <div className="kv-val">{String(latestTrack.order_id ?? '—')}</div>
                  <div className="kv-key">Status</div>
                  <div className="kv-val">{String(latestTrack.status ?? '—')}</div>
                  <div className="kv-key">Rider</div>
                  <div className="kv-val">{String(latestTrack.rider_id ?? 'unassigned')}</div>
                  <div className="kv-key">ETA</div>
                  <div className="kv-val">
                    {latestTrack.eta_seconds !== undefined && latestTrack.eta_seconds !== null
                      ? `${latestTrack.eta_seconds}s`
                      : '—'}
                  </div>
                  <div className="kv-key">Location</div>
                  <div className="kv-val">
                    {latestTrack.rider_location ? JSON.stringify(latestTrack.rider_location) : '—'}
                  </div>
                </div>
              )}
            </section>

            <section className="section">
              <div className="section-header">
                <h2 className="section-title">Event log</h2>
              </div>
              {trackEvents.length === 0 ? (
                <div className="empty-state">No events received yet. Subscribe to an order above.</div>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Time</th>
                        <th>Event</th>
                        <th>Payload</th>
                      </tr>
                    </thead>
                    <tbody className="mono">
                      {trackEvents.map((ev) => (
                        <tr key={ev.id}>
                          <td>{ev.ts}</td>
                          <td>{ev.event}</td>
                          <td>{JSON.stringify(ev.data)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </>
        )}
      </main>
    </div>
  )
}

export default App

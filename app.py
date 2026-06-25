from flask import Flask, render_template, jsonify
import requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

app = Flask(__name__)

CURRENCIES = {
    'AOA': 'Angola',
    'BWP': 'Botswana',
    'BIF': 'Burundi',
    'XOF': 'W. Africa (CFA)',
    'XAF': 'C. Africa (CFA)',
    'CDF': 'DR Congo',
    'ETB': 'Ethiopia',
    'GHS': 'Ghana',
    'KES': 'Kenya',
    'MGA': 'Madagascar',
    'MWK': 'Malawi',
    'MZN': 'Mozambique',
    'NGN': 'Nigeria',
    'RWF': 'Rwanda',
    'ZAR': 'South Africa',
    'SGD': 'Singapore',
    'TZS': 'Tanzania',
    'UGX': 'Uganda',
    'ZMW': 'Zambia',
    'ZWG': 'Zimbabwe',
    'PKR': 'Pakistan',
    'BDT': 'Bangladesh',
    'MMK': 'Myanmar',
    'VND': 'Vietnam',
}

# Currencies with no meaningful P2P liquidity on major exchanges
LOW_LIQUIDITY = {'GHS', 'ZWG', 'BIF', 'MGA', 'MWK', 'CDF', 'AOA', 'MMK'}

# NGN is blocked on Binance P2P due to regulatory restrictions
BINANCE_EXCLUDED = {'NGN'}

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Content-Type': 'application/json',
}


def get_official_rates():
    try:
        resp = requests.get('https://open.er-api.com/v6/latest/USD', timeout=10)
        data = resp.json()
        if data.get('result') == 'success':
            return data['rates']
    except Exception as e:
        print(f'Official rates error: {e}')
    return {}


def get_binance_p2p(currency, trade_type='BUY', asset='USDT'):
    """
    trade_type BUY  = user buys USDT (ask price in fiat)
    trade_type SELL = user sells USDT (bid price in fiat)
    """
    if currency in BINANCE_EXCLUDED:
        return None
    try:
        payload = {
            'asset': asset,
            'fiat': currency,
            'merchantCheck': False,
            'page': 1,
            'payTypes': [],
            'rows': 3,
            'tradeType': trade_type,
        }
        resp = requests.post(
            'https://p2p.binance.com/bapi/c2c/v2/friendly/c2c/adv/search',
            json=payload, headers=HEADERS, timeout=10
        )
        items = resp.json().get('data', [])
        if items:
            return float(items[0]['adv']['price'])
    except Exception as e:
        print(f'Binance P2P error {currency} {trade_type}: {e}')
    return None


def get_bybit_p2p(currency, side=1, asset='USDT'):
    """
    side=1 = sell ads, user buys USDT  (ask price)
    side=0 = buy ads,  user sells USDT (bid price)
    """
    try:
        params = {
            'tokenId': asset,
            'currencyId': currency,
            'side': side,
            'size': 3,
            'page': 1,
            'amount': '',
        }
        resp = requests.get(
            'https://api2.bybit.com/fiat/otc/item/online',
            params=params, headers=HEADERS, timeout=10
        )
        items = resp.json().get('result', {}).get('items', [])
        if items:
            return float(items[0]['price'])
    except Exception as e:
        print(f'Bybit P2P error {currency} side={side}: {e}')
    return None


def get_okx_p2p(currency, side='buy', asset='USDT'):
    """
    side=buy  = user buys USDT  (ask price)
    side=sell = user sells USDT (bid price)
    """
    try:
        params = {
            'quoteCurrency': currency,
            'baseCurrency': asset,
            'side': side,
            'paymentMethod': 'all',
            'userType': 'all',
            'showTrade': 'false',
            'showFollow': 'false',
            'showAlreadyTraded': 'false',
            'isAbleFilter': 'false',
        }
        resp = requests.get(
            'https://www.okx.com/v3/c2c/tradingOrders/books',
            params=params, headers=HEADERS, timeout=10
        )
        data = resp.json().get('data', {})
        items = data.get(side, [])
        if items:
            return float(items[0]['price'])
    except Exception as e:
        print(f'OKX P2P error {currency} {side}: {e}')
    return None


def calc_premium(p2p_price, official):
    if p2p_price and official:
        return round((p2p_price / official - 1) * 100, 2)
    return None


def calc_spread(ask, bid):
    if ask and bid and bid > 0:
        return round((ask / bid - 1) * 100, 2)
    return None


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/data')
def api_data():
    official_rates = get_official_rates()

    active = [c for c in CURRENCIES if c not in LOW_LIQUIDITY]

    tasks = {}
    with ThreadPoolExecutor(max_workers=24) as ex:
        for c in active:
            tasks[f'{c}_bn_ask'] = ex.submit(get_binance_p2p, c, 'BUY')
            tasks[f'{c}_bn_bid'] = ex.submit(get_binance_p2p, c, 'SELL')
            tasks[f'{c}_bb_ask'] = ex.submit(get_bybit_p2p, c, 1)
            tasks[f'{c}_bb_bid'] = ex.submit(get_bybit_p2p, c, 0)
            tasks[f'{c}_ok_ask'] = ex.submit(get_okx_p2p, c, 'buy')
            tasks[f'{c}_ok_bid'] = ex.submit(get_okx_p2p, c, 'sell')
        raw = {k: v.result() for k, v in tasks.items()}

    results = []
    for currency, country in CURRENCIES.items():
        official = official_rates.get(currency)
        low_liq = currency in LOW_LIQUIDITY

        entry = {
            'currency': currency,
            'country': country,
            'official_rate': official,
            'low_liquidity': low_liq,
            'exchanges': {},
        }

        if not low_liq:
            for exchange, ak, bk in [
                ('binance', f'{currency}_bn_ask', f'{currency}_bn_bid'),
                ('bybit',   f'{currency}_bb_ask', f'{currency}_bb_bid'),
                ('okx',     f'{currency}_ok_ask', f'{currency}_ok_bid'),
            ]:
                ask = raw.get(ak)
                bid = raw.get(bk)
                entry['exchanges'][exchange] = {
                    'ask': ask,
                    'bid': bid,
                    'ask_premium': calc_premium(ask, official),
                    'bid_premium': calc_premium(bid, official),
                    'spread': calc_spread(ask, bid),
                }

        results.append(entry)

    results.sort(key=lambda x: x['country'])

    return jsonify({
        'data': results,
        'timestamp': datetime.now(timezone.utc).isoformat(),
    })


if __name__ == '__main__':
    app.run(debug=True)

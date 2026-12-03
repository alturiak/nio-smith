# Plugin: coingecko

**Deprecated:** this plugin is no longer developed and will be removed in a future release. It keeps working until
then, and logs a warning when it's loaded.

Crypto Currency price related commands. Utilizes the free [CoinGeckoAPI](https://www.coingecko.com/en/api)

## Commands

### cgprice

Usage: `!cgprice <coin> [<versus_currency>]`  
Fetches the latest price data for `<coin>` in `<versus_currency>` (defaults to `eur` if not specified in config or command)

Example: the price of bitcoin in the default currency  
`!cgprice bitcoin`
> 1 bitcoin = 82345 eur

Example: the price of ethereum in US dollars  
`!cgprice eth usd`
> 1 eth = 3012.45 usd

Example: an unknown coin  
`!cgprice notacoin`
> Coin 'notacoin' not found. [List of supported coins](https://api.coingecko.com/api/v3/coins/list). Use `symbol` if its the only option without spaces

An unknown currency is answered with
`versus currency 'xyz' not found [List of supported versus currencies](https://api.coingecko.com/api/v3/simple/supported_vs_currencies)`.

### cgdetails

Usage: `!cgdetails <coin>`  
Fetches latest price in eur, usd and satoshi for `<coin>` aswell as price and market cap change over the last 24h

Example: `!cgdetails bitcoin`
> **[Bitcoin](http://www.bitcoin.org)**  
> btc | rank#1
>
> Price:
> - Euro: 82345€
> - Dollar: $95678
> - Satoshi: 100000000 sats
>
> Price change (last 24h):  
> +$1234.56 | +1.31% | 📈
>
> Market Cap change (last 24h):  
> +$24567890123 | +1.32% | 📈

Increases are green and marked 📈, decreases red and marked 📉.

## Configuration

Configuration options in `coingecko.yaml`

- `default_versus_currency`: default versus currency to use if nothing was specified in the `cgprice` command. If not set in config, this will default to `eur`. A full list of available versus_currencies can be found [via the CoinGeckoAPI endpoint](https://api.coingecko.com/api/v3/simple/supported_vs_currencies)

## External Requirements

- pycoingecko^=2.2.0

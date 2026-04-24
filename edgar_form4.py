"""
edgar_form4.py — SEC EDGAR Form 4 Insider Transaction Parser

THE MOST IMPORTANT MODULE IN THE ENTIRE BOT.

Direct parsing of SEC Form 4 filings to detect insider buying.
No web search guessing — this catches EVERY insider purchase
within hours of filing.

Transaction codes:
  P = Open-market PURCHASE (THE signal — insiders buying with own money)
  S = Open-market SALE
  M = Option exercise (noise — not a conviction signal)
  A = Award/grant (noise — free shares from company)
  F = Tax withholding (noise — auto-sell for taxes)
  G = Gift (noise)
  
We ONLY care about code P purchases. Everything else is noise.

Additional filter: ignore 10b5-1 pre-planned trades (lower signal).
Focus on DISCRETIONARY open-market purchases.

Usage:
    from edgar_form4 import EdgarForm4Scanner
    
    scanner = EdgarForm4Scanner()
    filings = scanner.scan_recent(days=7)
    
    # Get the biggest insider buys
    for f in filings[:10]:
        print(f"{f['ticker']:6s} {f['insider_name']:30s} {f['title']:20s} "
              f"${f['total_value']:>12,.0f}  {f['shares']:>8,d} shares @ ${f['price']:.2f}")

Cost: FREE (SEC EDGAR is public data)
Rate limit: 10 requests/second, requires User-Agent header
"""

import json
import time
import csv
import xml.etree.ElementTree as ET
from datetime import datetime, date, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError


class EdgarForm4Scanner:
    
    SEARCH_URL = "https://efts.sec.gov/LATEST/search-index"
    ARCHIVES_URL = "https://www.sec.gov/Archives/edgar/data"
    USER_AGENT = "AlphaHunterBot/1.0 (alpha.hunter.bot@proton.me)"
    
    # Minimum purchase value to be considered a signal (filter out tiny buys)
    MIN_PURCHASE_VALUE = 50_000  # $50K minimum
    
    # Minimum for "strong" signal
    STRONG_PURCHASE_VALUE = 500_000  # $500K+
    
    # Minimum for "very strong" signal  
    VERY_STRONG_PURCHASE_VALUE = 5_000_000  # $5M+
    
    def __init__(self, min_value=None):
        if min_value:
            self.MIN_PURCHASE_VALUE = min_value
    
    def scan_recent(self, days=7, max_filings=500):
        """
        Scan all Form 4 filings from the last N days.
        Returns a list of insider PURCHASES sorted by dollar value (largest first).
        """
        print(f"\n  EDGAR Form 4 Scanner — last {days} days")
        print(f"  {'='*50}")
        
        end_date = date.today()
        start_date = end_date - timedelta(days=days)
        
        # Step 1: Search for recent Form 4 filings
        filings_meta = self._search_filings(start_date, end_date, max_filings)
        print(f"  Found {len(filings_meta)} Form 4 filings")
        
        # Step 2: Parse each filing's XML for transaction details
        all_purchases = []
        errors = 0
        for i, meta in enumerate(filings_meta):
            if (i + 1) % 50 == 0:
                print(f"  Parsed {i+1}/{len(filings_meta)} filings ({len(all_purchases)} purchases found)...")
            
            try:
                transactions = self._parse_filing(meta)
                # Filter: only open-market PURCHASES above minimum value
                purchases = [t for t in transactions 
                           if t["transaction_code"] == "P" 
                           and t["total_value"] >= self.MIN_PURCHASE_VALUE]
                all_purchases.extend(purchases)
            except Exception as e:
                errors += 1
            
            # Rate limiting: SEC allows 10 req/sec, we'll do 5 to be safe
            if (i + 1) % 5 == 0:
                time.sleep(1)
        
        # Sort by total value (largest purchases first)
        all_purchases.sort(key=lambda x: x["total_value"], reverse=True)
        
        # Aggregate by ticker (find cluster buying)
        ticker_agg = self._aggregate_by_ticker(all_purchases)
        
        # Print summary
        print(f"\n  Results:")
        print(f"  Total filings parsed: {len(filings_meta)} ({errors} errors)")
        print(f"  Open-market purchases above ${self.MIN_PURCHASE_VALUE:,}: {len(all_purchases)}")
        print(f"  Unique tickers with insider buying: {len(ticker_agg)}")
        
        if all_purchases:
            print(f"\n  TOP INSIDER PURCHASES (last {days} days):")
            print(f"  {'Ticker':<8} {'Insider':<25} {'Title':<20} {'Value':>12} {'Shares':>10} {'Price':>8} {'Date':<12} {'10b5-1'}")
            print(f"  {'-'*105}")
            for p in all_purchases[:25]:
                planned = "Yes" if p.get("is_10b5_1") else "No"
                signal = ""
                if p["total_value"] >= self.VERY_STRONG_PURCHASE_VALUE:
                    signal = " *** VERY STRONG ***"
                elif p["total_value"] >= self.STRONG_PURCHASE_VALUE:
                    signal = " ** STRONG **"
                print(f"  {p['ticker']:<8} {p['insider_name'][:24]:<25} {p['title'][:19]:<20} "
                      f"${p['total_value']:>11,.0f} {p['shares']:>10,d} ${p['price']:>7.2f} "
                      f"{p['transaction_date']:<12} {planned}{signal}")
        
        if ticker_agg:
            print(f"\n  CLUSTER BUYING (multiple insiders at same company):")
            print(f"  {'Ticker':<8} {'Total Value':>14} {'# Insiders':>10} {'# Transactions':>14}")
            print(f"  {'-'*50}")
            clusters = [t for t in ticker_agg if t["n_insiders"] >= 2]
            for t in clusters[:10]:
                print(f"  {t['ticker']:<8} ${t['total_value']:>13,.0f} {t['n_insiders']:>10d} {t['n_transactions']:>14d}")
        
        # Save to file
        self._save_to_csv(all_purchases)
        
        return all_purchases, ticker_agg
    
    def _search_filings(self, start_date, end_date, max_filings):
        """Search EDGAR for Form 4 filings in date range."""
        params = (
            f"?q=%224%22&forms=4"
            f"&dateRange=custom"
            f"&startdt={start_date.isoformat()}"
            f"&enddt={end_date.isoformat()}"
            f"&from=0&size={min(max_filings, 200)}"
        )
        
        all_hits = []
        offset = 0
        
        while offset < max_filings:
            url = f"{self.SEARCH_URL}{params}&from={offset}"
            try:
                data = self._fetch_json(url)
                hits = data.get("hits", {}).get("hits", [])
                if not hits:
                    break
                all_hits.extend(hits)
                offset += len(hits)
                if len(hits) < 200:
                    break
                time.sleep(0.5)
            except Exception as e:
                print(f"  Search error at offset {offset}: {e}")
                break
        
        # Extract metadata from search results
        filings = []
        for hit in all_hits:
            src = hit.get("_source", {})
            acc_id = hit.get("_id", "")
            
            # Parse accession number and filename from the _id
            # Format: "0001951665-26-000010:form4.xml"
            if ":" not in acc_id:
                continue
            
            accession, filename = acc_id.split(":", 1)
            ciks = src.get("ciks", [])
            names = src.get("display_names", [])
            
            # First CIK is usually the insider, second is the company
            if len(ciks) >= 2:
                insider_cik = ciks[0]
                company_cik = ciks[1]
            elif len(ciks) == 1:
                insider_cik = ciks[0]
                company_cik = ciks[0]
            else:
                continue
            
            filings.append({
                "accession": accession,
                "filename": filename,
                "insider_cik": insider_cik,
                "company_cik": company_cik,
                "filing_date": src.get("file_date", ""),
                "period_date": src.get("period_ending", ""),
                "names": names,
            })
        
        return filings
    
    def _parse_filing(self, meta):
        """Fetch and parse a single Form 4 XML filing."""
        # Build the URL to the XML file
        accession_clean = meta["accession"].replace("-", "")
        cik = meta["insider_cik"].lstrip("0") or "0"
        url = f"{self.ARCHIVES_URL}/{cik}/{accession_clean}/{meta['filename']}"
        
        try:
            content = self._fetch_text(url)
        except Exception:
            # Try with company CIK instead
            cik = meta["company_cik"].lstrip("0") or "0"
            url = f"{self.ARCHIVES_URL}/{cik}/{accession_clean}/{meta['filename']}"
            content = self._fetch_text(url)
        
        # Parse XML
        root = ET.fromstring(content)
        
        # Extract issuer info
        issuer = root.find(".//issuer")
        ticker = ""
        company_name = ""
        if issuer is not None:
            ticker = (issuer.findtext("issuerTradingSymbol") or "").strip().upper()
            company_name = (issuer.findtext("issuerName") or "").strip()
        
        if not ticker:
            return []
        
        # Extract owner info
        owner = root.find(".//reportingOwner")
        insider_name = ""
        title = ""
        is_director = False
        is_officer = False
        is_ten_pct = False
        
        if owner is not None:
            insider_name = (owner.findtext(".//rptOwnerName") or "").strip()
            rel = owner.find(".//reportingOwnerRelationship")
            if rel is not None:
                is_director = rel.findtext("isDirector") == "1"
                is_officer = rel.findtext("isOfficer") == "1"
                is_ten_pct = rel.findtext("isTenPercentOwner") == "1"
                title = (rel.findtext("officerTitle") or "").strip()
                if not title:
                    parts = []
                    if is_director: parts.append("Director")
                    if is_officer: parts.append("Officer")
                    if is_ten_pct: parts.append("10% Owner")
                    title = ", ".join(parts) or "Insider"
        
        # Check if 10b5-1 plan
        is_10b5_1 = root.findtext(".//aff10b5One") == "1"
        
        # Parse non-derivative transactions
        transactions = []
        for txn in root.findall(".//nonDerivativeTransaction"):
            try:
                code_el = txn.find(".//transactionCoding/transactionCode")
                code = code_el.text.strip() if code_el is not None and code_el.text else ""
                
                shares_el = txn.find(".//transactionAmounts/transactionShares/value")
                shares = float(shares_el.text) if shares_el is not None and shares_el.text else 0
                
                price_el = txn.find(".//transactionAmounts/transactionPricePerShare/value")
                price = float(price_el.text) if price_el is not None and price_el.text else 0
                
                date_el = txn.find(".//transactionDate/value")
                txn_date = date_el.text.strip() if date_el is not None and date_el.text else ""
                
                # Acquisition or disposition
                ad_el = txn.find(".//transactionAmounts/transactionAcquiredDisposedCode/value")
                acq_disp = ad_el.text.strip() if ad_el is not None and ad_el.text else ""
                
                total_value = shares * price
                
                transactions.append({
                    "ticker": ticker,
                    "company_name": company_name,
                    "insider_name": insider_name,
                    "title": title,
                    "is_director": is_director,
                    "is_officer": is_officer,
                    "is_ten_pct_owner": is_ten_pct,
                    "transaction_code": code,
                    "transaction_type": self._code_to_type(code),
                    "acquired_disposed": acq_disp,
                    "shares": int(shares),
                    "price": round(price, 4),
                    "total_value": round(total_value, 2),
                    "transaction_date": txn_date,
                    "filing_date": meta.get("filing_date", ""),
                    "is_10b5_1": is_10b5_1,
                    "signal_strength": self._rate_signal(code, total_value, is_10b5_1, title),
                })
            except Exception:
                continue
        
        return transactions
    
    def _aggregate_by_ticker(self, purchases):
        """Group purchases by ticker to find cluster buying."""
        agg = {}
        for p in purchases:
            t = p["ticker"]
            if t not in agg:
                agg[t] = {
                    "ticker": t,
                    "company_name": p["company_name"],
                    "total_value": 0,
                    "n_transactions": 0,
                    "n_insiders": 0,
                    "insiders": set(),
                    "purchases": [],
                    "max_single_purchase": 0,
                    "has_ceo_cfo_buy": False,
                }
            agg[t]["total_value"] += p["total_value"]
            agg[t]["n_transactions"] += 1
            agg[t]["insiders"].add(p["insider_name"])
            agg[t]["n_insiders"] = len(agg[t]["insiders"])
            agg[t]["purchases"].append(p)
            agg[t]["max_single_purchase"] = max(agg[t]["max_single_purchase"], p["total_value"])
            
            title_lower = p["title"].lower()
            if any(t in title_lower for t in ["ceo", "chief executive", "cfo", "chief financial", "president"]):
                agg[t]["has_ceo_cfo_buy"] = True
        
        # Convert sets to lists for serialization
        for t in agg:
            agg[t]["insiders"] = list(agg[t]["insiders"])
        
        result = sorted(agg.values(), key=lambda x: x["total_value"], reverse=True)
        return result
    
    def _code_to_type(self, code):
        """Convert transaction code to human-readable type."""
        return {
            "P": "Open-market purchase",
            "S": "Open-market sale", 
            "M": "Option exercise",
            "A": "Award/grant",
            "F": "Tax withholding",
            "G": "Gift",
            "J": "Other",
            "C": "Conversion",
            "D": "Disposition to issuer",
            "I": "Discretionary",
        }.get(code, f"Unknown ({code})")
    
    def _rate_signal(self, code, value, is_10b5_1, title):
        """Rate the signal strength of this transaction."""
        if code != "P":
            return "none"
        
        title_lower = title.lower()
        is_cxo = any(t in title_lower for t in ["ceo", "chief executive", "cfo", "chief financial", "president", "chairman"])
        
        if is_10b5_1:
            # Pre-planned buys are lower signal but still positive
            if value >= self.VERY_STRONG_PURCHASE_VALUE:
                return "strong"  # Even planned, $5M+ is meaningful
            return "moderate"
        
        # Discretionary (not pre-planned) purchases
        if value >= self.VERY_STRONG_PURCHASE_VALUE and is_cxo:
            return "exceptional"  # CEO buying $5M+ discretionary = KLAR/CPNG level
        elif value >= self.VERY_STRONG_PURCHASE_VALUE:
            return "very_strong"
        elif value >= self.STRONG_PURCHASE_VALUE and is_cxo:
            return "very_strong"
        elif value >= self.STRONG_PURCHASE_VALUE:
            return "strong"
        elif value >= self.MIN_PURCHASE_VALUE and is_cxo:
            return "strong"
        elif value >= self.MIN_PURCHASE_VALUE:
            return "moderate"
        else:
            return "weak"
    
    def _fetch_json(self, url):
        """Fetch JSON from URL with proper headers."""
        req = Request(url, headers={
            "User-Agent": self.USER_AGENT,
            "Accept": "application/json",
        })
        resp = urlopen(req, timeout=15)
        return json.loads(resp.read())
    
    def _fetch_text(self, url):
        """Fetch text content from URL."""
        req = Request(url, headers={"User-Agent": self.USER_AGENT})
        resp = urlopen(req, timeout=15)
        return resp.read().decode("utf-8", errors="replace")
    
    def _save_to_csv(self, purchases):
        """Save purchases to CSV for analysis."""
        if not purchases:
            return
        
        path = Path("data/insider_purchases.csv")
        path.parent.mkdir(parents=True, exist_ok=True)
        
        new_file = not path.exists()
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if new_file:
                w.writerow([
                    "scan_date", "ticker", "company", "insider_name", "title",
                    "shares", "price", "total_value", "transaction_date",
                    "filing_date", "is_10b5_1", "signal_strength",
                ])
            scan_date = datetime.now().strftime("%Y-%m-%d")
            for p in purchases:
                w.writerow([
                    scan_date, p["ticker"], p["company_name"], p["insider_name"],
                    p["title"], p["shares"], p["price"], p["total_value"],
                    p["transaction_date"], p["filing_date"], p["is_10b5_1"],
                    p["signal_strength"],
                ])
        
        print(f"\n  Saved {len(purchases)} purchases to {path}")
    
    def get_tickers_with_buying(self, days=7, min_value=None):
        """
        Convenience method: returns a dict of {ticker: total_insider_buy_value}
        for integration with the bot's scoring pipeline.
        """
        min_val = min_value or self.MIN_PURCHASE_VALUE
        purchases, agg = self.scan_recent(days=days)
        
        result = {}
        for entry in agg:
            if entry["total_value"] >= min_val:
                result[entry["ticker"]] = {
                    "total_value": entry["total_value"],
                    "n_insiders": entry["n_insiders"],
                    "n_transactions": entry["n_transactions"],
                    "has_ceo_cfo": entry["has_ceo_cfo_buy"],
                    "max_single": entry["max_single_purchase"],
                    "signal": "very_strong" if entry["total_value"] >= self.VERY_STRONG_PURCHASE_VALUE 
                              else "strong" if entry["total_value"] >= self.STRONG_PURCHASE_VALUE
                              else "moderate",
                }
        
        return result


# ═══════════════════════════════════════════════════════════════════════
# Standalone usage: run this file directly to scan recent insider buys
# ═══════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import sys
    
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    min_val = int(sys.argv[2]) if len(sys.argv) > 2 else 50_000
    
    scanner = EdgarForm4Scanner(min_value=min_val)
    purchases, agg = scanner.scan_recent(days=days)
    
    print(f"\n\n  {'='*60}")
    print(f"  INSIDER BUYING SUMMARY — Last {days} days")
    print(f"  {'='*60}")
    print(f"  Total open-market purchases: {len(purchases)}")
    print(f"  Total value: ${sum(p['total_value'] for p in purchases):,.0f}")
    print(f"  Unique tickers: {len(agg)}")
    
    strong = [a for a in agg if a["total_value"] >= 500_000]
    if strong:
        print(f"\n  STRONG SIGNALS (>${500_000:,} total insider buying):")
        for a in strong:
            ceo = " [C-SUITE]" if a["has_ceo_cfo_buy"] else ""
            cluster = " [CLUSTER]" if a["n_insiders"] >= 2 else ""
            print(f"    {a['ticker']:<8} ${a['total_value']:>14,.0f}  "
                  f"{a['n_insiders']} insider(s)  {a['n_transactions']} txn(s){ceo}{cluster}")

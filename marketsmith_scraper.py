#!/usr/bin/env python3
import os
import sys
import time
import logging
import pandas as pd
import requests
from bs4 import BeautifulSoup
import re
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException

# ---------------- Logging ----------------
def setup_logging():
    os.makedirs("logs", exist_ok=True)
    log_path = os.path.join("logs", "MarketSmith_scraper.log")

    logger = logging.getLogger()
    logger.setLevel(logging.INFO)

    # Remove existing handlers
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)

    # File handler
    file_handler = logging.FileHandler(log_path, mode='a', encoding='utf-8')
    formatter = logging.Formatter("%(asctime)s — %(levelname)s — %(message)s")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # Console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    return log_path

log_path = setup_logging()
logging.info("Logging initialized.")

# ---------------- Selenium functions ----------------
def capture_mhtml(url, headless=True, max_retries=3):
    options = Options()
    options.add_argument("--disable-gpu")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--window-size=1920,1080")
    if headless:
        options.add_argument("--headless")

    for attempt in range(max_retries):
        driver = webdriver.Chrome(options=options)
        try:
            driver.get(url)
            WebDriverWait(driver, 15).until(
                EC.presence_of_element_located((By.XPATH,
                    "//h4[contains(., 'Buyer Demand') or contains(., 'EPS Strength') or contains(., 'Group Rank') or contains(., 'Price Strength')]"))
            )
            time.sleep(2)
            snapshot = driver.execute_cdp_cmd('Page.captureSnapshot', {})['data']
            return snapshot
        except TimeoutException:
            logging.warning(f"Timeout loading {url}, retry {attempt+1}")
        except Exception as e:
            logging.error(f"Error {url}: {e}")
        finally:
            driver.quit()
    return None

def decode_snapshot(snapshot):
    if snapshot is None:
        return None
    try:
        import quopri
        decoded = quopri.decodestring(snapshot).decode("utf-8", errors="ignore")
        return BeautifulSoup(decoded, "html.parser")
    except Exception as e:
        logging.error(f"Snapshot decode error: {e}")
        return None

def extract_metrics(soup):
    if soup is None:
        return {}

    def get_metric(label):
        try:
            element = soup.find(string=re.compile(re.escape(label), re.I))
            if element:
                for parent in element.parents:
                    if parent.find('b'):
                        return parent.find('b').get_text(strip=True)
                    if parent.find('strong'):
                        return parent.find('strong').get_text(strip=True)
            return "N/A"
        except Exception:
            return "Error"

    def get_group_rank():
        text = soup.get_text()
        match = re.search(r'Group Rank.*?(\d+)\s+of\s+\d+', text)
        return match.group(1) if match else "N/A"

    metrics = {
        'EPS Strength': get_metric('EPS Strength'),
        'Price Strength': get_metric('Price Strength'),
        'Buyer Demand': get_metric('Buyer Demand'),
        'Group Rank': get_group_rank()
    }
    return metrics

# ---------------- Main ----------------
if __name__ == "__main__":
    # Paths (assumes cloned repo + S3 sync done in EC2 user-data)
    uploads_folder = "uploads"
    os.makedirs(uploads_folder, exist_ok=True)
    input_file = os.path.join(uploads_folder, "raw_mapping_all_symbols.csv")
    output_file = os.path.join(uploads_folder, "mapping.csv")

    if not os.path.exists(input_file):
        logging.error(f"Input file not found: {input_file}")
        sys.exit(1)

    df = pd.read_csv(input_file)
    if 'Stock Name' not in df.columns:
        logging.error("CSV missing 'Stock Name' column")
        sys.exit(1)

    metric_cols = ['EPS Strength', 'Price Strength', 'Buyer Demand', 'Group Rank']
    for col in metric_cols:
        df[col] = "N/A"

    for idx, symbol in enumerate(df["Stock Name"]):
        logging.info(f"Processing {idx+1}/{len(df)}: {symbol}")
        url = f"https://marketsmithindia.com/mstool/eval/{symbol}/evaluation.jsp#/"
        snapshot = capture_mhtml(url)
        soup = decode_snapshot(snapshot)
        metrics = extract_metrics(soup)

        for col in metric_cols:
            df.loc[idx, col] = metrics.get(col, "N/A")

        if (idx + 1) % 5 == 0:
            df.to_csv(input_file, index=False)
            logging.info(f"Progress saved after {idx+1} symbols")

    # Save final output
    df.to_csv(output_file, index=False)
    logging.info(f"All metrics saved to {output_file}")

    # ---------------- Setup Case Classification ----------------
    def stock_case(row):
        try:
            if float(row.get("Price Strength", 0)) < 80:
                return None
            matches = 1
            if float(row.get("EPS Strength", 0)) >= 80:
                matches += 1
            if str(row.get("Buyer Demand","")).upper().startswith(("A","B")):
                matches += 1
            if float(row.get("Group Rank", 100)) < 40:
                matches += 1
            return {4:"Case A", 3:"Case B", 2:"Case C"}.get(matches)
        except:
            return None

    df["Setup_Case"] = df.apply(stock_case, axis=1)
    filtered_df = df[df["Setup_Case"].notnull()]
    filtered_df.to_csv(output_file, index=False)
    logging.info(f"✅ Saved filtered setups ({len(filtered_df)} symbols) → {output_file}")

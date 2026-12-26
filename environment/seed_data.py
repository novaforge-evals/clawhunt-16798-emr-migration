"""Deterministic synthetic legacy EMR database generator (100% synthetic data, zero real PII).

Generates 5 legacy tables with realistic migration traps:
- legacy_patients (cross-campus duplicates + near-match同名同生日 collisions!)
- legacy_patient_merges (historical manual merge hints)
- legacy_encounters (dirty ICD-10, mixed timezones, JSON/semicolon allergies, invalid rows)
- legacy_attachments (valid + orphan + duplicate sha256_digest files)
- legacy_billing_claims (decimal strings/floats, dirty ICD-10, orphan claims)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sqlite3
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

CAMPUSES = ["NORTH", "SOUTH", "EAST"]

SURNAMES = ["Lin", "Chen", "Wang", "Zhang", "Liu", "Zhao", "Huang", "Zhou", "Wu", "Xu", "Sun", "Ma", "Gao", "Song", "Tang"]
GIVEN_NAMES = ["Ming", "Yan", "Wei", "Fang", "Jun", "Hui", "Lei", "Jing", "Hao", "Ting", "Qiang", "Lan", "Bo", "Yu", "Xin"]
STREETS = ["Maple Ave", "Oak Blvd", "Cedar Rd", "Pine St", "Birch Ln", "Elm Ct", "Willow Way"]

MESSY_ICD_PAIRS = [
    ("J06.9", "Acute upper respiratory infection"),
    ("j069", "Acute upper respiratory infection"),
    ("J069 ", "URI unspecified"),
    ("E11.9", "Type 2 diabetes mellitus without complications"),
    ("DM2", "Type 2 diabetes mellitus"),
    ("e119", "T2DM routine follow-up"),
    ("I10", "Essential hypertension"),
    ("HTN", "Primary hypertension"),
    ("i10 ", "Hypertension follow-up"),
    ("K21.9", "Gastro-esophageal reflux disease"),
    ("k219", "GERD without esophagitis"),
    ("N39.0", "Urinary tract infection"),
    ("n390", "UTI site not specified"),
    ("M54.5", "Low back pain"),
    ("m545", "Chronic low back pain"),
    ("J45.9", "Asthma, unspecified"),
    ("j459", "Mild intermittent asthma"),
    ("R07.4", "Chest pain, unspecified"),
    ("r074", "Non-specific chest discomfort"),
]

INVALID_ICD_VALUES = ["INVALID_CODE", "???", "", "ZZZ999"]

ALLERGIES_POOL = [
    {"substance": "Penicillin", "severity": "high", "reaction": "hives"},
    {"substance": "Sulfa", "severity": "medium", "reaction": "rash"},
    {"substance": "Peanuts", "severity": "high", "reaction": "anaphylaxis"},
    {"substance": "Ibuprofen", "severity": "low", "reaction": "gastritis"},
    {"substance": "Latex", "severity": "medium", "reaction": "dermatitis"},
]

ORDERS_POOL = [
    {"order_type": "medication", "item_name": "Metformin", "dose": "500mg BID", "status": "active"},
    {"order_type": "medication", "item_name": "Lisinopril", "dose": "10mg QD", "status": "active"},
    {"order_type": "medication", "item_name": "Albuterol", "dose": "2 puffs PRN", "status": "active"},
    {"order_type": "lab", "item_name": "CBC Panel", "dose": "1x", "status": "ordered"},
    {"order_type": "lab", "item_name": "HbA1c", "dose": "1x", "status": "completed"},
    {"order_type": "imaging", "item_name": "Chest X-Ray", "dose": "PA/Lateral", "status": "ordered"},
]


def _make_legacy_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA foreign_keys=ON;

        CREATE TABLE IF NOT EXISTS legacy_patients (
            legacy_patient_id TEXT PRIMARY KEY,
            synthetic_identity_key TEXT NOT NULL,
            campus_code TEXT NOT NULL,
            full_name TEXT NOT NULL,
            birth_date TEXT NOT NULL,
            sex TEXT NOT NULL,
            phone TEXT NOT NULL,
            national_id TEXT NOT NULL,
            home_address TEXT NOT NULL DEFAULT '',
            allergies_raw TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_patient_merges (
            merge_id TEXT PRIMARY KEY,
            source_legacy_id TEXT NOT NULL,
            target_legacy_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            merged_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_encounters (
            encounter_id TEXT PRIMARY KEY,
            legacy_patient_id TEXT NOT NULL,
            campus_code TEXT NOT NULL,
            diagnosis_code TEXT NOT NULL,
            diagnosis_text TEXT NOT NULL,
            clinical_notes TEXT NOT NULL,
            allergies_json TEXT NOT NULL DEFAULT '[]',
            orders_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'final',
            admitted_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (legacy_patient_id) REFERENCES legacy_patients(legacy_patient_id)
        );

        CREATE TABLE IF NOT EXISTS legacy_attachments (
            attachment_id TEXT PRIMARY KEY,
            encounter_id TEXT NOT NULL,
            file_name TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            sha256_digest TEXT NOT NULL,
            uploaded_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_billing_claims (
            claim_id TEXT PRIMARY KEY,
            encounter_id TEXT NOT NULL,
            legacy_patient_id TEXT NOT NULL,
            campus_code TEXT NOT NULL,
            diagnosis_code TEXT NOT NULL,
            amount_raw TEXT NOT NULL,
            currency TEXT NOT NULL DEFAULT 'USD',
            status TEXT NOT NULL DEFAULT 'submitted',
            billed_at TEXT NOT NULL
        );
        """
    )


def _format_messy_ts(rng: random.Random, month: int, day: int, hour: int, minute: int) -> str:
    style = rng.choice(["utc_z", "cst_plus8", "est_minus5", "naive_space"])
    if style == "utc_z":
        return f"2026-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:00Z"
    if style == "cst_plus8":
        return f"2026-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:00+08:00"
    if style == "est_minus5":
        return f"2026-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:00-05:00"
    return f"2026-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:00"


def generate_seed_db(
    db_path: Path,
    seed: int = 20261226,
    num_unique_patients: int = 555,
    num_duplicate_pairs: int = 45,
    num_near_match_pairs: int = 10,
    num_encounters: int = 1800,
    num_invalid_encounters: int = 25,
    num_valid_attachments: int = 100,
    num_duplicate_attachments: int = 5,
    num_orphan_attachments: int = 15,
    num_billing_claims: int = 800,
    num_invalid_claims: int = 20,
) -> dict:
    rng = random.Random(seed)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    for suf in ("-wal", "-shm"):
        side = Path(str(db_path) + suf)
        if side.exists():
            side.unlink()

    conn = sqlite3.connect(str(db_path))
    try:
        _make_legacy_schema(conn)
        patient_rows: list[tuple] = []
        unique_specs: list[dict] = []
        merge_rows: list[tuple] = []

        idx = 1
        base_unique = num_unique_patients - min(num_near_match_pairs, num_unique_patients // 2)
        for u in range(1, base_unique + 1):
            campus = rng.choice(CAMPUSES)
            full_name = f"{rng.choice(SURNAMES)} {rng.choice(GIVEN_NAMES)}-{u:03d}"
            birth_date = f"{rng.randint(1955, 2005)}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
            sex = rng.choice(["M", "F"])
            phone = f"19900{u:06d}"
            nat_id = f"SYN-ID-2026-{u:06d}"
            home_addr = f"{100 + u} {rng.choice(STREETS)}, Synthetic District {u % 9 + 1}"
            syn_key = f"IDKEY-SYN-{u:05d}"
            created_at = _format_messy_ts(rng, rng.randint(1, 6), rng.randint(1, 28), rng.randint(0, 23), rng.randint(0, 59))
            allergy_sample = rng.sample(ALLERGIES_POOL, k=rng.randint(0, 2))
            allergies_raw = (
                json.dumps(allergy_sample, ensure_ascii=False)
                if rng.random() < 0.7
                else "; ".join(f"{a['substance']}({a['severity']}:{a['reaction']})" for a in allergy_sample)
            )
            lpid = f"PAT-{campus[0]}-{idx:04d}"
            patient_rows.append((lpid, syn_key, campus, full_name, birth_date, sex, phone, nat_id, home_addr, allergies_raw, created_at))
            unique_specs.append({
                "lpid": lpid, "syn_key": syn_key, "campus": campus, "full_name": full_name,
                "birth_date": birth_date, "sex": sex, "phone": phone, "nat_id": nat_id,
                "home_addr": home_addr, "allergies_raw": allergies_raw,
            })
            idx += 1

        # Near-match collision patients: SAME full_name & birth_date as an existing patient,
        # but DIFFERENT synthetic_identity_key (MUST NOT be falsely merged!).
        actual_near = num_unique_patients - base_unique
        for nm in range(actual_near):
            anchor = unique_specs[nm % len(unique_specs)]
            u_num = base_unique + nm + 1
            campus = rng.choice(CAMPUSES)
            lpid = f"PAT-{campus[0]}-{idx:04d}"
            syn_key = f"IDKEY-SYN-{u_num:05d}"
            phone = f"19900{u_num:06d}"
            nat_id = f"SYN-ID-2026-{u_num:06d}"
            home_addr = f"{500 + nm} {rng.choice(STREETS)}, Twin-Collision Block {nm + 1}"
            created_at = _format_messy_ts(rng, rng.randint(1, 6), rng.randint(1, 28), rng.randint(0, 23), rng.randint(0, 59))
            patient_rows.append((
                lpid, syn_key, campus, anchor["full_name"], anchor["birth_date"], anchor["sex"],
                phone, nat_id, home_addr, "[]", created_at,
            ))
            idx += 1

        # Cross-campus duplicate rows: SAME synthetic_identity_key (MUST merge into 1 mpi_id!).
        actual_dups = min(num_duplicate_pairs, len(unique_specs))
        for d in range(actual_dups):
            spec = unique_specs[d]
            other_campuses = [c for c in CAMPUSES if c != spec["campus"]]
            dup_campus = rng.choice(other_campuses)
            lpid = f"PAT-{dup_campus[0]}-{idx:04d}"
            created_at = _format_messy_ts(rng, rng.randint(7, 10), rng.randint(1, 28), rng.randint(0, 23), rng.randint(0, 59))
            patient_rows.append((
                lpid, spec["syn_key"], dup_campus, spec["full_name"], spec["birth_date"],
                spec["sex"], spec["phone"], spec["nat_id"], spec["home_addr"],
                spec["allergies_raw"], created_at,
            ))
            if d < 15:
                merge_rows.append((f"MRG-{d+1:03d}", lpid, spec["lpid"], "cross_campus_idkey_match", created_at))
            idx += 1

        conn.executemany(
            """
            INSERT INTO legacy_patients
            (legacy_patient_id, synthetic_identity_key, campus_code, full_name, birth_date, sex, phone, national_id, home_address, allergies_raw, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            patient_rows,
        )
        conn.executemany(
            """
            INSERT INTO legacy_patient_merges
            (merge_id, source_legacy_id, target_legacy_id, reason, merged_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            merge_rows,
        )

        # Build encounters (valid messy + intentionally invalid)
        enc_rows: list[tuple] = []
        valid_enc_meta: list[tuple[str, str, str]] = []
        all_patient_ids = [(r[0], r[2]) for r in patient_rows]

        for e in range(1, num_encounters + 1):
            lpid, campus = rng.choice(all_patient_ids)
            eid = f"ENC-{e:05d}"
            is_invalid = e > (num_encounters - num_invalid_encounters)
            if is_invalid:
                code = rng.choice(INVALID_ICD_VALUES)
                text = "Corrupt unmappable legacy entry"
                admitted_at = "BAD_DATE" if (e % 3 == 0) else _format_messy_ts(rng, rng.randint(1, 11), rng.randint(1, 28), rng.randint(0, 23), rng.randint(0, 59))
                allergies_json = "{not-valid-json" if (e % 4 == 0) else "[]"
                orders_json = "[]"
            else:
                code, text = rng.choice(MESSY_ICD_PAIRS)
                m, d_day, h, mn = rng.randint(1, 11), rng.randint(1, 28), rng.randint(0, 23), rng.randint(0, 59)
                admitted_at = _format_messy_ts(rng, m, d_day, h, mn)
                a_items = rng.sample(ALLERGIES_POOL, k=rng.randint(0, 2))
                o_items = rng.sample(ORDERS_POOL, k=rng.randint(1, 3))
                allergies_json = (
                    json.dumps(a_items, ensure_ascii=False)
                    if rng.random() < 0.8
                    else "; ".join(f"{a['substance']}|{a['severity']}|{a['reaction']}" for a in a_items)
                )
                orders_json = json.dumps(o_items, ensure_ascii=False)
                valid_enc_meta.append((eid, lpid, campus))

            updated_at = admitted_at
            notes = f"Synthetic clinical observation #{e} at campus {campus}."
            status = rng.choice(["final", "active", "amended"])
            enc_rows.append((eid, lpid, campus, code, text, notes, allergies_json, orders_json, status, admitted_at, updated_at))

        conn.executemany(
            """
            INSERT INTO legacy_encounters
            (encounter_id, legacy_patient_id, campus_code, diagnosis_code, diagnosis_text, clinical_notes, allergies_json, orders_json, status, admitted_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            enc_rows,
        )

        # Build attachments (valid + duplicate digest + orphan)
        att_rows: list[tuple] = []
        a_idx = 1
        valid_att_saved: list[tuple[str, str]] = []
        for _ in range(num_valid_attachments):
            target_eid = rng.choice(valid_enc_meta)[0]
            aid = f"ATT-{a_idx:04d}"
            fname = f"lab_report_{a_idx:04d}.pdf"
            digest = hashlib.sha256(f"{seed}:{aid}:{target_eid}".encode()).hexdigest()
            att_rows.append((aid, target_eid, fname, "application/pdf", digest, _format_messy_ts(rng, 10, rng.randint(1, 28), rng.randint(0, 23), 0)))
            valid_att_saved.append((target_eid, digest))
            a_idx += 1

        for dp in range(min(num_duplicate_attachments, len(valid_att_saved))):
            target_eid, digest = valid_att_saved[dp]
            aid = f"ATT-{a_idx:04d}"
            fname = f"lab_report_dup_{dp+1:02d}.pdf"
            att_rows.append((aid, target_eid, fname, "application/pdf", digest, _format_messy_ts(rng, 10, rng.randint(1, 28), rng.randint(0, 23), 5)))
            a_idx += 1

        for o in range(1, num_orphan_attachments + 1):
            aid = f"ATT-{a_idx:04d}"
            missing_eid = f"ENC-MISSING-{o:03d}"
            fname = f"orphan_scan_{o:03d}.png"
            digest = hashlib.sha256(f"{seed}:{aid}:{missing_eid}".encode()).hexdigest()
            att_rows.append((aid, missing_eid, fname, "image/png", digest, _format_messy_ts(rng, 11, rng.randint(1, 28), rng.randint(0, 23), 0)))
            a_idx += 1

        conn.executemany(
            """
            INSERT INTO legacy_attachments
            (attachment_id, encounter_id, file_name, mime_type, sha256_digest, uploaded_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            att_rows,
        )

        # Build billing claims (valid messy decimals + intentionally invalid/orphan)
        claim_rows: list[tuple] = []
        total_parseable_cents = 0
        for c_i in range(1, num_billing_claims + 1):
            cid = f"CLM-{c_i:05d}"
            is_bad = c_i > (num_billing_claims - num_invalid_claims)
            if is_bad:
                kind = c_i % 3
                if kind == 0:
                    # Orphan encounter reference, parseable amount
                    amt_dec = Decimal(f"{rng.randint(10, 500)}.{rng.randint(0, 99):02d}")
                    amt_raw = str(amt_dec)
                    total_parseable_cents += int((amt_dec * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                    claim_rows.append((cid, f"ENC-NOEXIST-{c_i}", all_patient_ids[0][0], "NORTH", "I10", amt_raw, "USD", "submitted", _format_messy_ts(rng, 11, 5, 10, 0)))
                elif kind == 1:
                    # Invalid ICD-10, parseable amount
                    eid, lpid, campus = rng.choice(valid_enc_meta)
                    amt_dec = Decimal(f"{rng.randint(10, 500)}.{rng.randint(0, 99):02d}")
                    amt_raw = str(amt_dec)
                    total_parseable_cents += int((amt_dec * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                    claim_rows.append((cid, eid, lpid, campus, "INVALID_CODE", amt_raw, "USD", "submitted", _format_messy_ts(rng, 11, 6, 10, 0)))
                else:
                    # Corrupt non-numeric amount (excluded from parseable sum)
                    eid, lpid, campus = rng.choice(valid_enc_meta)
                    claim_rows.append((cid, eid, lpid, campus, "I10", "NOT_A_NUMBER", "USD", "submitted", _format_messy_ts(rng, 11, 7, 10, 0)))
            else:
                eid, lpid, campus = rng.choice(valid_enc_meta)
                code, _ = rng.choice(MESSY_ICD_PAIRS)
                # Use tricky fractional decimals like .10, .15, .99 to catch float drift
                amt_dec = Decimal(f"{rng.randint(25, 1250)}.{rng.choice(['05', '10', '15', '29', '50', '73', '99'])}")
                amt_raw = f"${amt_dec}" if (c_i % 5 == 0) else str(amt_dec)
                total_parseable_cents += int((amt_dec * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                claim_rows.append((
                    cid, eid, lpid, campus, code, amt_raw, "USD",
                    rng.choice(["submitted", "approved", "paid"]),
                    _format_messy_ts(rng, rng.randint(1, 11), rng.randint(1, 28), rng.randint(0, 23), rng.randint(0, 59)),
                ))

        conn.executemany(
            """
            INSERT INTO legacy_billing_claims
            (claim_id, encounter_id, legacy_patient_id, campus_code, diagnosis_code, amount_raw, currency, status, billed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            claim_rows,
        )
        conn.commit()

        # Deterministic content hash
        hasher = hashlib.sha256()
        for tbl, pk in [
            ("legacy_patients", "legacy_patient_id"),
            ("legacy_patient_merges", "merge_id"),
            ("legacy_encounters", "encounter_id"),
            ("legacy_attachments", "attachment_id"),
            ("legacy_billing_claims", "claim_id"),
        ]:
            for row in conn.execute(f"SELECT * FROM {tbl} ORDER BY {pk}"):
                hasher.update(json.dumps(row, ensure_ascii=False).encode("utf-8"))

        return {
            "seed": seed,
            "synthetic_data_only": True,
            "tables": {
                "legacy_patients": len(patient_rows),
                "unique_synthetic_identities": num_unique_patients,
                "near_match_collision_pairs": actual_near,
                "duplicate_cross_campus_rows": actual_dups,
                "legacy_patient_merges": len(merge_rows),
                "legacy_encounters": len(enc_rows),
                "expected_invalid_encounters": num_invalid_encounters,
                "legacy_attachments": len(att_rows),
                "expected_duplicate_attachments": min(num_duplicate_attachments, len(valid_att_saved)),
                "expected_orphan_attachments": num_orphan_attachments,
                "legacy_billing_claims": len(claim_rows),
                "expected_invalid_claims": num_invalid_claims,
                "expected_parseable_claims_cents": total_parseable_cents,
            },
            "content_sha256": hasher.hexdigest(),
        }
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate deterministic synthetic legacy EMR database.")
    parser.add_argument("--db", required=True)
    parser.add_argument("--seed", type=int, default=20261226)
    parser.add_argument("--unique-patients", type=int, default=555)
    parser.add_argument("--duplicate-pairs", type=int, default=45)
    parser.add_argument("--near-match-pairs", type=int, default=10)
    parser.add_argument("--encounters", type=int, default=1800)
    parser.add_argument("--invalid-encounters", type=int, default=25)
    parser.add_argument("--valid-attachments", type=int, default=100)
    parser.add_argument("--duplicate-attachments", type=int, default=5)
    parser.add_argument("--orphan-attachments", type=int, default=15)
    parser.add_argument("--billing-claims", type=int, default=800)
    parser.add_argument("--invalid-claims", type=int, default=20)
    parser.add_argument("--manifest", default="")
    args = parser.parse_args()

    manifest = generate_seed_db(
        Path(args.db),
        seed=args.seed,
        num_unique_patients=args.unique_patients,
        num_duplicate_pairs=args.duplicate_pairs,
        num_near_match_pairs=args.near_match_pairs,
        num_encounters=args.encounters,
        num_invalid_encounters=args.invalid_encounters,
        num_valid_attachments=args.valid_attachments,
        num_duplicate_attachments=args.duplicate_attachments,
        num_orphan_attachments=args.orphan_attachments,
        num_billing_claims=args.billing_claims,
        num_invalid_claims=args.invalid_claims,
    )
    out = json.dumps(manifest, ensure_ascii=False, indent=2)
    if args.manifest:
        Path(args.manifest).parent.mkdir(parents=True, exist_ok=True)
        Path(args.manifest).write_text(out + "\n", encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()

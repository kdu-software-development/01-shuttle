import sqlite3
import hashlib
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "shuttle.db"

PASSWORD_SALT = b"kdu-shuttle-v1"


def hash_password(password):

    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        PASSWORD_SALT,
        120000
    )

    return digest.hex()

# 학교 공식 자료에 차량 좌석 정원이 없기 때문에
# 예약 기능 구현을 위한 임시 테스트 정원
DEFAULT_CAPACITY = 40


conn = sqlite3.connect(DB_PATH)
cursor = conn.cursor()

cursor.execute("PRAGMA foreign_keys = ON")


# =========================================================
# 기존 테이블 삭제
# =========================================================

cursor.execute("DROP TABLE IF EXISTS reservation")
cursor.execute("DROP TABLE IF EXISTS shuttle_schedule")
cursor.execute("DROP TABLE IF EXISTS route")
cursor.execute("DROP TABLE IF EXISTS student")


# =========================================================
# 학생
# =========================================================

cursor.execute("""
CREATE TABLE student (
    student_id TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL
)
""")


# =========================================================
# 셔틀 시간표
# =========================================================

cursor.execute("""
CREATE TABLE shuttle_schedule (

    schedule_id INTEGER PRIMARY KEY AUTOINCREMENT,

    route_order INTEGER NOT NULL,

    route_name TEXT NOT NULL,

    direction TEXT NOT NULL
        CHECK(direction IN ('등교', '하교')),

    departure_place TEXT NOT NULL,

    departure_time TEXT NOT NULL,

    stop_place TEXT,

    stop_time TEXT,

    arrival_place TEXT NOT NULL,

    arrival_time TEXT NOT NULL,

    monday_count INTEGER NOT NULL DEFAULT 0,

    tuesday_count INTEGER NOT NULL DEFAULT 0,

    wednesday_count INTEGER NOT NULL DEFAULT 0,

    thursday_count INTEGER NOT NULL DEFAULT 0,

    friday_count INTEGER NOT NULL DEFAULT 0,

    via_okjeong INTEGER NOT NULL DEFAULT 0,

    capacity INTEGER NOT NULL

)
""")


# =========================================================
# 예약
# =========================================================

cursor.execute("""
CREATE TABLE reservation (

    reservation_id INTEGER PRIMARY KEY AUTOINCREMENT,

    student_id TEXT NOT NULL,

    schedule_id INTEGER NOT NULL,

    ride_date TEXT NOT NULL,

    bus_number INTEGER,

    seat_number INTEGER,

    reservation_order INTEGER,

    wait_order INTEGER,

    status TEXT NOT NULL DEFAULT 'RESERVED'
        CHECK(
            status IN (
                'RESERVED',
                'WAITING',
                'CANCELLED',
                'COMPLETED',
                'NO_SHOW'
            )
        ),

    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY (student_id)
        REFERENCES student(student_id),

    FOREIGN KEY (schedule_id)
        REFERENCES shuttle_schedule(schedule_id)

)
""")


# =========================================================
# 예약 무결성 인덱스
# =========================================================

# 동일 운행/날짜/차량에서 활성 예약 좌석 중복 방지
cursor.execute("""
CREATE UNIQUE INDEX
IF NOT EXISTS ux_reservation_active_seat
ON reservation (
    schedule_id,
    ride_date,
    bus_number,
    seat_number
)
WHERE
    status = 'RESERVED'
    AND bus_number IS NOT NULL
    AND seat_number IS NOT NULL
""")

# 대기 순번 조회 및 재정렬 보조
cursor.execute("""
CREATE INDEX
IF NOT EXISTS ix_reservation_waitlist
ON reservation (
    schedule_id,
    ride_date,
    status,
    wait_order
)
""")


# =========================================================
# 테스트 학생
# =========================================================

cursor.executemany("INSERT INTO student (student_id, password_hash) VALUES (?, ?)", [(student_id, hash_password("1234")) for student_id in ("2221010", "0000001")])
# =========================================================
# 공식 셔틀 시간표
# =========================================================

schedules = [

    # =====================================================
    # 도봉산역 등교
    # =====================================================

    (
        1,
        "도봉산역",
        "등교",
        "도봉산역 1호선 1번 출구 우영아파트 앞 (김근태기념도서관 건너편)",
        "08:50",
        None,
        None,
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "09:20",
        4, 4, 4, 4, 1,
        0,
        DEFAULT_CAPACITY
    ),

    (
        1,
        "도봉산역",
        "등교",
        "도봉산역 1호선 1번 출구 우영아파트 앞 (김근태기념도서관 건너편)",
        "09:50",
        None,
        None,
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "10:20",
        3, 3, 3, 3, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        1,
        "도봉산역",
        "등교",
        "도봉산역 1호선 1번 출구 우영아파트 앞 (김근태기념도서관 건너편)",
        "10:50",
        None,
        None,
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "11:20",
        2, 2, 2, 2, 0,
        0,
        DEFAULT_CAPACITY
    ),


    # =====================================================
    # 도봉산역 하교
    # =====================================================

    (
        1,
        "도봉산역",
        "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "16:30",
        None,
        None,
        "도봉산역",
        "17:00",
        2, 2, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        1,
        "도봉산역",
        "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "17:30",
        None,
        None,
        "도봉산역",
        "18:00",
        2, 2, 1, 1, 1,
        0,
        DEFAULT_CAPACITY
    ),

    (
        1,
        "도봉산역",
        "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "18:30",
        None,
        None,
        "도봉산역",
        "19:00",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),


    # =====================================================
    # 양주역 등교
    # =====================================================

    (
        2,
        "양주역",
        "등교",
        "양주역 2번 출구 횡단보도 건넌 후 오른쪽 300M (택시정류장 지나서)",
        "08:00",
        "덕현초교, 덕고개",
        "08:05",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "08:30",
        1, 1, 1, 1, 0,
        1,
        DEFAULT_CAPACITY
    ),

    (
        2,
        "양주역",
        "등교",
        "양주역 2번 출구 횡단보도 건넌 후 오른쪽 300M (택시정류장 지나서)",
        "08:45",
        "덕현초교, 덕고개",
        "08:50",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "09:05",
        0, 0, 0, 0, 1,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2,
        "양주역",
        "등교",
        "양주역 2번 출구 횡단보도 건넌 후 오른쪽 300M (택시정류장 지나서)",
        "08:50",
        "덕현초교, 덕고개",
        "08:55",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "09:10",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2,
        "양주역",
        "등교",
        "양주역 2번 출구 횡단보도 건넌 후 오른쪽 300M (택시정류장 지나서)",
        "09:10",
        "덕현초교, 덕고개",
        "09:15",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "09:30",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2,
        "양주역",
        "등교",
        "양주역 2번 출구 횡단보도 건넌 후 오른쪽 300M (택시정류장 지나서)",
        "09:40",
        "덕현초교, 덕고개",
        "09:45",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "10:00",
        0, 0, 0, 0, 1,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2,
        "양주역",
        "등교",
        "양주역 2번 출구 횡단보도 건넌 후 오른쪽 300M (택시정류장 지나서)",
        "09:50",
        "덕현초교, 덕고개",
        "09:55",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "10:10",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2,
        "양주역",
        "등교",
        "양주역 2번 출구 횡단보도 건넌 후 오른쪽 300M (택시정류장 지나서)",
        "10:30",
        "덕현초교, 덕고개",
        "10:35",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "10:50",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2,
        "양주역",
        "등교",
        "양주역 2번 출구 횡단보도 건넌 후 오른쪽 300M (택시정류장 지나서)",
        "11:10",
        "덕현초교, 덕고개",
        "11:15",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "11:30",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),


    # =====================================================
    # 양주역 하교
    # =====================================================

    (
        2, "양주역", "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "13:30",
        "덕현초교, 덕고개",
        "잠시 정차",
        "양주역",
        "13:50",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2, "양주역", "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "14:00",
        "덕현초교, 덕고개",
        "잠시 정차",
        "양주역",
        "14:20",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2, "양주역", "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "14:30",
        "덕현초교, 덕고개",
        "잠시 정차",
        "양주역",
        "14:50",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2, "양주역", "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "15:30",
        "덕현초교, 덕고개",
        "잠시 정차",
        "양주역",
        "15:50",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2, "양주역", "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "16:10",
        "덕현초교, 덕고개",
        "잠시 정차",
        "양주역",
        "16:30",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2, "양주역", "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "17:00",
        "덕현초교, 덕고개",
        "잠시 정차",
        "양주역",
        "17:20",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2, "양주역", "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "17:40",
        "덕현초교, 덕고개",
        "잠시 정차",
        "양주역",
        "18:00",
        0, 0, 0, 0, 1,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2, "양주역", "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "17:45",
        "덕현초교, 덕고개",
        "잠시 정차",
        "양주역",
        "18:05",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        2, "양주역", "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "18:30",
        "덕현초교, 덕고개",
        "잠시 정차",
        "양주역",
        "18:50",
        1, 1, 1, 1, 1,
        1,
        DEFAULT_CAPACITY
    ),


    # =====================================================
    # 의정부 중앙역 등교
    # =====================================================

    (
        3,
        "의정부 중앙역",
        "등교",
        "의정부 중앙역 1번 출구 근처 프렌즈동물병원 앞",
        "08:50",
        "의정부 제일교회 맞은편 아웃백 앞",
        "08:55",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "09:20",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        3,
        "의정부 중앙역",
        "등교",
        "의정부 중앙역 1번 출구 근처 프렌즈동물병원 앞",
        "09:50",
        "의정부 제일교회 맞은편 아웃백 앞",
        "09:55",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "10:25",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),


    # =====================================================
    # 의정부 중앙역 하교
    # =====================================================

    (
        3,
        "의정부 중앙역",
        "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "14:00",
        "의정부 중앙역 1번 출구 근처 프렌즈동물병원 앞",
        "14:10",
        "의정부 제일교회 맞은편 아웃백 앞",
        "14:25",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    ),

    (
        3,
        "의정부 중앙역",
        "하교",
        "경동대학교 메트로폴캠퍼스 정문 앞",
        "15:00",
        "의정부 중앙역 1번 출구 근처 프렌즈동물병원 앞",
        "15:10",
        "의정부 제일교회 맞은편 아웃백 앞",
        "15:25",
        1, 1, 1, 1, 0,
        0,
        DEFAULT_CAPACITY
    )
]


cursor.executemany("""
INSERT INTO shuttle_schedule (

    route_order,
    route_name,
    direction,

    departure_place,
    departure_time,

    stop_place,
    stop_time,

    arrival_place,
    arrival_time,

    monday_count,
    tuesday_count,
    wednesday_count,
    thursday_count,
    friday_count,

    via_okjeong,

    capacity

)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
""", schedules)


conn.commit()


# =========================================================
# 확인
# =========================================================

cursor.execute("""
SELECT COUNT(*)
FROM shuttle_schedule
""")

schedule_count = cursor.fetchone()[0]


print()
print("==========================================")
print("경동대학교 셔틀버스 DB 생성 완료")
print("==========================================")
print(f"등록된 시간표 수: {schedule_count}")
print()


cursor.execute("""
SELECT
    route_name,
    direction,
    departure_time,
    arrival_time
FROM shuttle_schedule
ORDER BY
    route_order,
    CASE
        WHEN direction = '등교' THEN 1
        ELSE 2
    END,
    departure_time
""")


for row in cursor.fetchall():
    print(row)


conn.close()


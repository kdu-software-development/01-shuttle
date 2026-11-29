from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    flash
)

import os
import secrets
import sqlite3
import random
import hashlib
import hmac

from pathlib import Path
from functools import wraps
from datetime import datetime, timedelta, time


# =========================================================
# Flask 설정
# =========================================================

app = Flask(__name__)

app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "shuttle.db"


@app.get("/healthz")
def health():
    return {"status": "ok"}


@app.before_request
def require_driver_demo_login():
    if os.environ.get("SHUTTLE_PUBLIC_DEMO") == "1" and request.endpoint in {
        "driver", "driver_complete", "driver_no_show"
    }:
        if "student_id" not in session:
            return redirect(url_for("home"))


# =========================================================
# 비밀번호 해시
# =========================================================

PASSWORD_SALT = b"kdu-shuttle-v1"


def hash_password(password):

    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        PASSWORD_SALT,
        120000
    )

    return digest.hex()


def check_password(
    stored_hash,
    password
):

    if not stored_hash:
        return False

    return hmac.compare_digest(
        stored_hash,
        hash_password(password)
    )

# 프로젝트에서 정의한 노쇼 운영 정책
NO_SHOW_LIMIT = 3
NO_SHOW_WINDOW_DAYS = 30


# =========================================================
# DB 연결
# =========================================================

def get_db_connection():

    conn = sqlite3.connect(
        DB_PATH,
        timeout=5
    )

    conn.row_factory = sqlite3.Row

    conn.execute("PRAGMA busy_timeout = 5000")

    conn.execute("PRAGMA foreign_keys = ON")

    return conn


# =========================================================
# 로그인 확인
# =========================================================

def login_required(view_function):

    @wraps(view_function)
    def wrapped_view(*args, **kwargs):

        if "student_id" not in session:

            return redirect(
                url_for("home")
            )

        return view_function(
            *args,
            **kwargs
        )

    return wrapped_view


# =========================================================
# 해당 날짜 운행 대수 확인
# =========================================================

def get_bus_count(schedule, ride_date):

    weekday_columns = {
        0: "monday_count",
        1: "tuesday_count",
        2: "wednesday_count",
        3: "thursday_count",
        4: "friday_count"
    }

    column = weekday_columns.get(
        ride_date.weekday()
    )

    # 토 / 일
    if column is None:
        return 0

    return schedule[column]


# =========================================================
# 예약 가능 시간 검사
#
# 전날 18:30부터
# 해당 버스 출발 10분 전까지
# =========================================================

def check_reservation_time(
    schedule,
    ride_date
):

    now = datetime.now()

    departure_time = datetime.strptime(
        schedule["departure_time"],
        "%H:%M"
    ).time()

    departure_datetime = datetime.combine(
        ride_date,
        departure_time
    )

    reservation_open_datetime = datetime.combine(
        ride_date - timedelta(days=1),
        time(18, 30)
    )

    reservation_close_datetime = (
        departure_datetime
        - timedelta(minutes=10)
    )

    if now < reservation_open_datetime:

        return (
            False,
            "예약은 탑승일 전날 18:30부터 가능합니다."
        )

    if now >= reservation_close_datetime:

        return (
            False,
            "예약은 해당 셔틀버스 출발 10분 전까지만 가능합니다."
        )

    return (
        True,
        None
    )


# =========================================================
# 취소 마감 계산
#
# 버스 출발 10분 전
# =========================================================

def get_cancel_deadline(
    ride_date_text,
    departure_time_text
):

    ride_date = datetime.strptime(
        ride_date_text,
        "%Y-%m-%d"
    ).date()

    departure_time = datetime.strptime(
        departure_time_text,
        "%H:%M"
    ).time()

    departure_datetime = datetime.combine(
        ride_date,
        departure_time
    )

    return (
        departure_datetime
        - timedelta(minutes=10)
    )


# =========================================================
# 버스 출발 시각 계산
# 기사 처리 가능 여부 확인에 사용
# =========================================================

def get_departure_datetime(
    ride_date_text,
    departure_time_text
):

    ride_date = datetime.strptime(
        ride_date_text,
        "%Y-%m-%d"
    ).date()

    departure_time = datetime.strptime(
        departure_time_text,
        "%H:%M"
    ).time()

    return datetime.combine(
        ride_date,
        departure_time
    )


# =========================================================
# 최근 노쇼 횟수
#
# 프로젝트 운영 정책:
# 최근 30일 동안 노쇼 3회 이상이면 신규 예약 및
# 대기 등록을 제한한다.
# =========================================================

def get_recent_no_show_count(
    conn,
    student_id
):

    cutoff_date = (
        datetime.now().date()
        - timedelta(days=NO_SHOW_WINDOW_DAYS)
    ).isoformat()

    return conn.execute("""
        SELECT COUNT(*)
        FROM reservation
        WHERE student_id = ?
          AND status = 'NO_SHOW'
          AND ride_date >= ?
    """, (
        student_id,
        cutoff_date
    )).fetchone()[0]


def is_reservation_restricted(
    conn,
    student_id
):

    no_show_count = get_recent_no_show_count(
        conn,
        student_id
    )

    return (
        no_show_count >= NO_SHOW_LIMIT,
        no_show_count
    )


# =========================================================
# 대기 순번 재정렬
# =========================================================

def resequence_waitlist(
    conn,
    schedule_id,
    ride_date_text
):

    waiting_rows = conn.execute("""
        SELECT reservation_id
        FROM reservation
        WHERE schedule_id = ?
          AND ride_date = ?
          AND status = 'WAITING'
        ORDER BY
            wait_order,
            created_at,
            reservation_id
    """, (
        schedule_id,
        ride_date_text
    )).fetchall()

    for wait_order, row in enumerate(
        waiting_rows,
        start=1
    ):

        conn.execute("""
            UPDATE reservation
            SET wait_order = ?
            WHERE reservation_id = ?
        """, (
            wait_order,
            row["reservation_id"]
        ))


# =========================================================
# 취소 좌석에 대기 1순위 자동 승격
# =========================================================

def promote_next_waiting(
    conn,
    schedule_id,
    ride_date_text,
    bus_number,
    seat_number
):

    if (
        bus_number is None
        or seat_number is None
    ):
        return None

    waiting = conn.execute("""
        SELECT reservation_id
        FROM reservation
        WHERE schedule_id = ?
          AND ride_date = ?
          AND status = 'WAITING'
        ORDER BY
            wait_order,
            created_at,
            reservation_id
        LIMIT 1
    """, (
        schedule_id,
        ride_date_text
    )).fetchone()

    if waiting is None:
        return None

    reservation_order = conn.execute("""
        SELECT
            COALESCE(
                MAX(reservation_order),
                0
            ) + 1
        FROM reservation
        WHERE schedule_id = ?
          AND ride_date = ?
    """, (
        schedule_id,
        ride_date_text
    )).fetchone()[0]

    conn.execute("""
        UPDATE reservation
        SET
            status = 'RESERVED',
            bus_number = ?,
            seat_number = ?,
            reservation_order = ?,
            wait_order = NULL
        WHERE reservation_id = ?
          AND status = 'WAITING'
    """, (
        bus_number,
        seat_number,
        reservation_order,
        waiting["reservation_id"]
    ))

    resequence_waitlist(
        conn,
        schedule_id,
        ride_date_text
    )

    return waiting["reservation_id"]


# =========================================================
# 1. 학번 인증
# =========================================================

@app.route(
    "/",
    methods=["GET", "POST"]
)
def home():

    message = None

    if request.method == "POST":

        student_id = request.form.get(
            "student_id",
            ""
        ).strip()

        password = request.form.get(
            "password",
            ""
        )

        if not student_id or not password:

            message = "학번과 비밀번호를 모두 입력해주세요."

            return render_template(
                "index.html",
                message=message
            )

        conn = get_db_connection()

        student = conn.execute("""
            SELECT
                student_id,
                password_hash
            FROM student
            WHERE student_id = ?
        """, (
            student_id,
        )).fetchone()

        conn.close()

        if (
            student
            and check_password(
                student["password_hash"],
                password
            )
        ):

            session.clear()

            session["student_id"] = student_id

            return redirect(
                url_for("main")
            )

        message = "학번 또는 비밀번호가 올바르지 않습니다."

    return render_template(
        "index.html",
        message=message
    )


# =========================================================
# 2. 메인 화면
# =========================================================

@app.route("/main")
@login_required
def main():

    student_id = session["student_id"]

    conn = get_db_connection()

    restricted, no_show_count = (
        is_reservation_restricted(
            conn,
            student_id
        )
    )

    conn.close()

    return render_template(
        "main.html",
        student_id=student_id,
        no_show_count=no_show_count,
        no_show_limit=NO_SHOW_LIMIT,
        no_show_window_days=NO_SHOW_WINDOW_DAYS,
        reservation_restricted=restricted
    )


# =========================================================
# 3. 시간표 조회
# =========================================================

@app.route("/timetable")
@login_required
def timetable():

    conn = get_db_connection()

    shuttles = conn.execute("""
        SELECT

            schedule_id,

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

            via_okjeong

        FROM shuttle_schedule

        ORDER BY

            route_order,

            CASE
                WHEN direction = '등교'
                THEN 1
                ELSE 2
            END,

            departure_time
    """).fetchall()

    conn.close()

    return render_template(
        "timetable.html",
        shuttles=shuttles
    )


# =========================================================
# 4. 예약 신청
# =========================================================

@app.route(
    "/reserve",
    methods=["GET", "POST"]
)
@login_required
def reserve():

    student_id = session["student_id"]

    conn = get_db_connection()

    restricted, no_show_count = (
        is_reservation_restricted(
            conn,
            student_id
        )
    )

    schedules = conn.execute("""
        SELECT *
        FROM shuttle_schedule

        ORDER BY

            route_order,

            CASE
                WHEN direction = '등교'
                THEN 1
                ELSE 2
            END,

            departure_time
    """).fetchall()


    # =====================================================
    # POST : 예약 처리
    # =====================================================

    if request.method == "POST":

        if restricted:

            conn.close()

            flash(
                f"최근 {NO_SHOW_WINDOW_DAYS}일 동안 노쇼가 "
                f"{no_show_count}회 발생하여 신규 예약이 제한되었습니다."
            )

            return redirect(
                url_for("main")
            )

        ride_date_text = request.form.get(
            "ride_date",
            ""
        )

        schedule_id_text = request.form.get(
            "schedule_id",
            ""
        )


        # 입력값 확인
        if (
            not ride_date_text
            or not schedule_id_text
        ):

            conn.close()

            flash(
                "탑승 날짜와 셔틀버스를 모두 선택해주세요."
            )

            return redirect(
                url_for("reserve")
            )


        try:

            ride_date = datetime.strptime(
                ride_date_text,
                "%Y-%m-%d"
            ).date()

            schedule_id = int(
                schedule_id_text
            )

        except ValueError:

            conn.close()

            flash(
                "잘못된 예약 정보입니다."
            )

            return redirect(
                url_for("reserve")
            )


        schedule = conn.execute("""
            SELECT *
            FROM shuttle_schedule
            WHERE schedule_id = ?
        """, (
            schedule_id,
        )).fetchone()


        if schedule is None:

            conn.close()

            flash(
                "존재하지 않는 셔틀버스입니다."
            )

            return redirect(
                url_for("reserve")
            )


        # 요일별 운행 여부
        bus_count = get_bus_count(
            schedule,
            ride_date
        )


        if bus_count <= 0:

            conn.close()

            flash(
                "선택한 날짜에는 해당 셔틀버스가 운행하지 않습니다."
            )

            return redirect(
                url_for("reserve")
            )


        # 예약 시간 검사
        available, message = (
            check_reservation_time(
                schedule,
                ride_date
            )
        )


        if not available:

            conn.close()

            flash(message)

            return redirect(
                url_for("reserve")
            )


        # DB 쓰기 잠금
        conn.execute(
            "BEGIN IMMEDIATE"
        )


        # 같은 날 같은 방향 중복 검사
        duplicate = conn.execute("""
            SELECT
                r.reservation_id

            FROM reservation r

            JOIN shuttle_schedule s
                ON r.schedule_id
                = s.schedule_id

            WHERE

                r.student_id = ?

                AND r.ride_date = ?

                AND s.direction = ?

                AND r.status IN (
                    'RESERVED',
                    'WAITING'
                )
        """, (

            student_id,
            ride_date_text,
            schedule["direction"]

        )).fetchone()


        if duplicate:

            conn.rollback()
            conn.close()

            flash(
                "같은 날 같은 방향의 예약은 한 번만 가능합니다."
            )

            return redirect(
                url_for("reserve")
            )


        # 차량별 예약 인원
        reserved_rows = conn.execute("""
            SELECT

                bus_number,

                COUNT(*) AS reserved_count

            FROM reservation

            WHERE

                schedule_id = ?

                AND ride_date = ?

                AND status = 'RESERVED'

            GROUP BY bus_number
        """, (

            schedule_id,
            ride_date_text

        )).fetchall()


        reserved_count_by_bus = {

            row["bus_number"]:
            row["reserved_count"]

            for row in reserved_rows

        }


        capacity = schedule["capacity"]

        assigned_bus_number = None


        # 빈 차량 찾기
        for bus_number in range(
            1,
            bus_count + 1
        ):

            current_count = (
                reserved_count_by_bus.get(
                    bus_number,
                    0
                )
            )

            if current_count < capacity:

                assigned_bus_number = (
                    bus_number
                )

                break


        # 전 차량 만석
        if assigned_bus_number is None:

            conn.rollback()
            conn.close()

            return redirect(
                url_for(
                    "waitlist_confirm",
                    schedule_id=schedule_id,
                    ride_date=ride_date_text
                )
            )


        # 현재 사용 중인 좌석
        used_seat_rows = conn.execute("""
            SELECT seat_number

            FROM reservation

            WHERE

                schedule_id = ?

                AND ride_date = ?

                AND bus_number = ?

                AND status = 'RESERVED'
        """, (

            schedule_id,
            ride_date_text,
            assigned_bus_number

        )).fetchall()


        used_seats = {

            row["seat_number"]

            for row in used_seat_rows

            if row["seat_number"]
            is not None

        }


        available_seats = [

            seat_number

            for seat_number in range(
                1,
                capacity + 1
            )

            if seat_number
            not in used_seats

        ]


        # 좌석 임의 배정
        seat_number = random.choice(
            available_seats
        )


        # 예약 순번
        reservation_order = conn.execute("""
            SELECT

                COALESCE(
                    MAX(reservation_order),
                    0
                ) + 1

            FROM reservation

            WHERE

                schedule_id = ?

                AND ride_date = ?
        """, (

            schedule_id,
            ride_date_text

        )).fetchone()[0]


        # 예약 저장
        cursor = conn.execute("""
            INSERT INTO reservation (

                student_id,
                schedule_id,
                ride_date,

                bus_number,
                seat_number,

                reservation_order,
                wait_order,

                status

            )

            VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?
            )
        """, (

            student_id,
            schedule_id,
            ride_date_text,

            assigned_bus_number,
            seat_number,

            reservation_order,
            None,

            "RESERVED"

        ))


        reservation_id = (
            cursor.lastrowid
        )


        conn.commit()
        conn.close()


        return render_template(
            "reservation_success.html",

            result_type="reserved",

            reservation_id=reservation_id,

            ride_date=ride_date_text,

            route_name=
            schedule["route_name"],

            direction=
            schedule["direction"],

            departure_place=
            schedule["departure_place"],

            departure_time=
            schedule["departure_time"],

            arrival_place=
            schedule["arrival_place"],

            arrival_time=
            schedule["arrival_time"],

            bus_number=
            assigned_bus_number,

            seat_number=
            seat_number,

            reservation_order=
            reservation_order
        )


    # GET
    conn.close()


    return render_template(
        "reserve.html",

        schedules=schedules,

        today=(
            datetime.now()
            .date()
            .isoformat()
        ),

        no_show_count=no_show_count,
        no_show_limit=NO_SHOW_LIMIT,
        no_show_window_days=NO_SHOW_WINDOW_DAYS,
        reservation_restricted=restricted
    )


# =========================================================
# 5. 대기 등록 확인
# =========================================================

@app.route("/waitlist-confirm")
@login_required
def waitlist_confirm():

    schedule_id = request.args.get(
        "schedule_id",
        type=int
    )

    ride_date = request.args.get(
        "ride_date",
        ""
    )


    if (
        not schedule_id
        or not ride_date
    ):

        flash(
            "잘못된 대기 등록 요청입니다."
        )

        return redirect(
            url_for("reserve")
        )


    conn = get_db_connection()

    schedule = conn.execute("""
        SELECT *
        FROM shuttle_schedule
        WHERE schedule_id = ?
    """, (
        schedule_id,
    )).fetchone()

    conn.close()


    if schedule is None:

        flash(
            "해당 셔틀버스를 찾을 수 없습니다."
        )

        return redirect(
            url_for("reserve")
        )


    return render_template(
        "waitlist_confirm.html",
        schedule=schedule,
        ride_date=ride_date
    )


# =========================================================
# 6. 대기 등록
# =========================================================

@app.route(
    "/waitlist",
    methods=["POST"]
)
@login_required
def waitlist():

    student_id = session["student_id"]

    schedule_id = request.form.get(
        "schedule_id",
        type=int
    )

    ride_date_text = request.form.get(
        "ride_date",
        ""
    )


    if (
        not schedule_id
        or not ride_date_text
    ):

        flash(
            "잘못된 대기 등록 요청입니다."
        )

        return redirect(
            url_for("reserve")
        )


    try:

        ride_date = datetime.strptime(
            ride_date_text,
            "%Y-%m-%d"
        ).date()

    except ValueError:

        flash(
            "잘못된 날짜입니다."
        )

        return redirect(
            url_for("reserve")
        )


    conn = get_db_connection()

    restricted, no_show_count = (
        is_reservation_restricted(
            conn,
            student_id
        )
    )

    if restricted:

        conn.close()

        flash(
            f"최근 {NO_SHOW_WINDOW_DAYS}일 동안 노쇼가 "
            f"{no_show_count}회 발생하여 대기 등록이 제한되었습니다."
        )

        return redirect(
            url_for("main")
        )

    schedule = conn.execute("""
        SELECT *
        FROM shuttle_schedule
        WHERE schedule_id = ?
    """, (
        schedule_id,
    )).fetchone()


    if schedule is None:

        conn.close()

        flash(
            "존재하지 않는 셔틀버스입니다."
        )

        return redirect(
            url_for("reserve")
        )


    bus_count = get_bus_count(
        schedule,
        ride_date
    )


    if bus_count <= 0:

        conn.close()

        flash(
            "해당 날짜에는 운행하지 않습니다."
        )

        return redirect(
            url_for("reserve")
        )


    available, message = (
        check_reservation_time(
            schedule,
            ride_date
        )
    )


    if not available:

        conn.close()

        flash(message)

        return redirect(
            url_for("reserve")
        )


    conn.execute(
        "BEGIN IMMEDIATE"
    )


    duplicate = conn.execute("""
        SELECT
            r.reservation_id

        FROM reservation r

        JOIN shuttle_schedule s
            ON r.schedule_id
            = s.schedule_id

        WHERE

            r.student_id = ?

            AND r.ride_date = ?

            AND s.direction = ?

            AND r.status IN (
                'RESERVED',
                'WAITING'
            )
    """, (

        student_id,
        ride_date_text,
        schedule["direction"]

    )).fetchone()


    if duplicate:

        conn.rollback()
        conn.close()

        flash(
            "이미 같은 날 같은 방향의 예약 또는 대기 등록이 있습니다."
        )

        return redirect(
            url_for("reserve")
        )


    # 정말 만석인지 재확인
    reserved_rows = conn.execute("""
        SELECT

            bus_number,

            COUNT(*) AS reserved_count

        FROM reservation

        WHERE

            schedule_id = ?

            AND ride_date = ?

            AND status = 'RESERVED'

        GROUP BY bus_number
    """, (

        schedule_id,
        ride_date_text

    )).fetchall()


    reserved_count_by_bus = {

        row["bus_number"]:
        row["reserved_count"]

        for row in reserved_rows

    }


    capacity = schedule["capacity"]

    all_full = True


    for bus_number in range(
        1,
        bus_count + 1
    ):

        current_count = (
            reserved_count_by_bus.get(
                bus_number,
                0
            )
        )

        if current_count < capacity:

            all_full = False
            break


    if not all_full:

        conn.rollback()
        conn.close()

        flash(
            "현재 빈 좌석이 생겼습니다. 일반 예약을 다시 진행해주세요."
        )

        return redirect(
            url_for("reserve")
        )


    # 대기 순번
    wait_order = conn.execute("""
        SELECT

            COALESCE(
                MAX(wait_order),
                0
            ) + 1

        FROM reservation

        WHERE

            schedule_id = ?

            AND ride_date = ?

            AND status = 'WAITING'
    """, (

        schedule_id,
        ride_date_text

    )).fetchone()[0]


    cursor = conn.execute("""
        INSERT INTO reservation (

            student_id,
            schedule_id,
            ride_date,

            bus_number,
            seat_number,

            reservation_order,
            wait_order,

            status

        )

        VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?
        )
    """, (

        student_id,
        schedule_id,
        ride_date_text,

        None,
        None,

        None,
        wait_order,

        "WAITING"

    ))


    reservation_id = (
        cursor.lastrowid
    )


    conn.commit()
    conn.close()


    return render_template(
        "reservation_success.html",

        result_type="waiting",

        reservation_id=reservation_id,

        ride_date=ride_date_text,

        route_name=
        schedule["route_name"],

        direction=
        schedule["direction"],

        departure_place=
        schedule["departure_place"],

        departure_time=
        schedule["departure_time"],

        arrival_place=
        schedule["arrival_place"],

        arrival_time=
        schedule["arrival_time"],

        wait_order=wait_order
    )


# =========================================================
# 7. 예약 내역 조회
# =========================================================

@app.route("/reservations")
@login_required
def reservations():

    student_id = session["student_id"]

    conn = get_db_connection()

    rows = conn.execute("""
        SELECT

            r.reservation_id,

            r.ride_date,

            r.bus_number,
            r.seat_number,

            r.reservation_order,
            r.wait_order,

            r.status,
            r.created_at,

            s.route_name,
            s.direction,

            s.departure_place,
            s.departure_time,

            s.arrival_place,
            s.arrival_time

        FROM reservation r

        JOIN shuttle_schedule s
            ON r.schedule_id
            = s.schedule_id

        WHERE
            r.student_id = ?

        ORDER BY

            r.ride_date DESC,

            s.departure_time DESC,

            r.reservation_id DESC
    """, (
        student_id,
    )).fetchall()


    conn.close()


    reservation_list = []

    now = datetime.now()


    for row in rows:

        item = dict(row)

        try:

            cancel_deadline = (
                get_cancel_deadline(
                    item["ride_date"],
                    item["departure_time"]
                )
            )

            item["cancel_deadline"] = (
                cancel_deadline.strftime(
                    "%Y-%m-%d %H:%M"
                )
            )

            item["cancelable"] = (

                item["status"]
                in (
                    "RESERVED",
                    "WAITING"
                )

                and

                now < cancel_deadline
            )

        except ValueError:

            item["cancel_deadline"] = "-"

            item["cancelable"] = False


        reservation_list.append(
            item
        )


    return render_template(
        "reservation_history.html",
        reservations=reservation_list
    )


# =========================================================
# 8. 예약 취소
# =========================================================

@app.route(
    "/reservation/<int:reservation_id>/cancel",
    methods=["POST"]
)
@login_required
def cancel_reservation(
    reservation_id
):

    student_id = session["student_id"]

    conn = get_db_connection()


    reservation = conn.execute("""
        SELECT

            r.reservation_id,

            r.ride_date,

            r.schedule_id,

            r.bus_number,

            r.seat_number,

            r.status,

            s.route_name,

            s.direction,

            s.departure_time

        FROM reservation r

        JOIN shuttle_schedule s
            ON r.schedule_id
            = s.schedule_id

        WHERE

            r.reservation_id = ?

            AND r.student_id = ?
    """, (

        reservation_id,
        student_id

    )).fetchone()


    if reservation is None:

        conn.close()

        flash(
            "해당 예약을 찾을 수 없습니다."
        )

        return redirect(
            url_for("reservations")
        )


    if reservation["status"] not in (
        "RESERVED",
        "WAITING"
    ):

        conn.close()

        flash(
            "이미 처리된 예약은 취소할 수 없습니다."
        )

        return redirect(
            url_for("reservations")
        )


    try:

        cancel_deadline = (
            get_cancel_deadline(
                reservation["ride_date"],
                reservation["departure_time"]
            )
        )

    except ValueError:

        conn.close()

        flash(
            "예약 시간 정보를 확인할 수 없습니다."
        )

        return redirect(
            url_for("reservations")
        )


    if datetime.now() >= cancel_deadline:

        conn.close()

        flash(
            "예약 취소는 해당 버스 출발 10분 전까지만 가능합니다."
        )

        return redirect(
            url_for("reservations")
        )


    conn.execute(
        "BEGIN IMMEDIATE"
    )


    current = conn.execute("""
        SELECT
            status,
            schedule_id,
            ride_date,
            bus_number,
            seat_number

        FROM reservation

        WHERE

            reservation_id = ?

            AND student_id = ?
    """, (

        reservation_id,
        student_id

    )).fetchone()


    if (
        current is None

        or

        current["status"]
        not in (
            "RESERVED",
            "WAITING"
        )
    ):

        conn.rollback()
        conn.close()

        flash(
            "예약 상태가 이미 변경되었습니다."
        )

        return redirect(
            url_for("reservations")
        )


    previous_status = current["status"]

    conn.execute("""
        UPDATE reservation

        SET status = 'CANCELLED'

        WHERE

            reservation_id = ?

            AND student_id = ?
    """, (

        reservation_id,
        student_id

    ))


    promoted_reservation_id = None

    if previous_status == "RESERVED":

        promoted_reservation_id = (
            promote_next_waiting(
                conn,
                current["schedule_id"],
                current["ride_date"],
                current["bus_number"],
                current["seat_number"]
            )
        )

    elif previous_status == "WAITING":

        resequence_waitlist(
            conn,
            current["schedule_id"],
            current["ride_date"]
        )


    conn.commit()
    conn.close()


    if promoted_reservation_id is not None:

        flash(
            "예약이 취소되었고 대기 1순위가 자동으로 예약 전환되었습니다."
        )

    else:

        flash(
            "예약이 취소되었습니다."
        )


    return redirect(
        url_for("reservations")
    )


# =========================================================
# 9. 기사용 예약자 명단
# =========================================================

@app.route("/driver")
def driver():

    selected_date = request.args.get(
        "ride_date",
        datetime.now().date().isoformat()
    )


    # 날짜 형식 검증
    try:

        datetime.strptime(
            selected_date,
            "%Y-%m-%d"
        )

    except ValueError:

        selected_date = (
            datetime.now()
            .date()
            .isoformat()
        )


    conn = get_db_connection()


    rows = conn.execute("""
        SELECT

            r.reservation_id,

            r.student_id,

            r.ride_date,

            r.bus_number,

            r.seat_number,

            r.reservation_order,

            r.status,

            s.route_name,

            s.direction,

            s.departure_place,

            s.departure_time,

            s.arrival_place,

            s.arrival_time

        FROM reservation r

        JOIN shuttle_schedule s
            ON r.schedule_id
            = s.schedule_id

        WHERE

            r.ride_date = ?

            AND r.status IN (
                'RESERVED',
                'COMPLETED',
                'NO_SHOW'
            )

        ORDER BY

            s.departure_time,

            s.route_order,

            r.bus_number,

            r.seat_number
    """, (
        selected_date,
    )).fetchall()


    conn.close()


    driver_list = []

    now = datetime.now()


    for row in rows:

        item = dict(row)


        try:

            departure_datetime = (
                get_departure_datetime(
                    item["ride_date"],
                    item["departure_time"]
                )
            )


            item["departure_reached"] = (
                now >= departure_datetime
            )


        except ValueError:

            item["departure_reached"] = False


        item["processable"] = (

            item["status"] == "RESERVED"

            and

            item["departure_reached"]
        )


        driver_list.append(
            item
        )


    return render_template(
        "driver.html",

        reservations=driver_list,

        selected_date=selected_date
    )


# =========================================================
# 10. 기사 - 탑승 완료 처리
# =========================================================

@app.route(
    "/driver/reservation/<int:reservation_id>/complete",
    methods=["POST"]
)
def driver_complete(
    reservation_id
):

    conn = get_db_connection()


    reservation = conn.execute("""
        SELECT

            r.reservation_id,

            r.ride_date,

            r.status,

            s.departure_time

        FROM reservation r

        JOIN shuttle_schedule s
            ON r.schedule_id
            = s.schedule_id

        WHERE
            r.reservation_id = ?
    """, (
        reservation_id,
    )).fetchone()


    if reservation is None:

        conn.close()

        flash(
            "예약 정보를 찾을 수 없습니다."
        )

        return redirect(
            url_for("driver")
        )


    if reservation["status"] != "RESERVED":

        conn.close()

        flash(
            "이미 처리된 예약입니다."
        )

        return redirect(
            url_for(
                "driver",
                ride_date=
                reservation["ride_date"]
            )
        )


    # 출발 시각 도래 여부
    departure_datetime = (
        get_departure_datetime(
            reservation["ride_date"],
            reservation["departure_time"]
        )
    )


    if datetime.now() < departure_datetime:

        conn.close()

        flash(
            "아직 버스 출발 시각이 되지 않았습니다."
        )

        return redirect(
            url_for(
                "driver",
                ride_date=
                reservation["ride_date"]
            )
        )


    conn.execute(
        "BEGIN IMMEDIATE"
    )


    current = conn.execute("""
        SELECT status

        FROM reservation

        WHERE reservation_id = ?
    """, (
        reservation_id,
    )).fetchone()


    if (
        current is None

        or

        current["status"] != "RESERVED"
    ):

        conn.rollback()
        conn.close()

        flash(
            "예약 상태가 이미 변경되었습니다."
        )

        return redirect(
            url_for(
                "driver",
                ride_date=
                reservation["ride_date"]
            )
        )


    conn.execute("""
        UPDATE reservation

        SET status = 'COMPLETED'

        WHERE reservation_id = ?
    """, (
        reservation_id,
    ))


    conn.commit()
    conn.close()


    flash(
        "탑승 완료 처리되었습니다."
    )


    return redirect(
        url_for(
            "driver",
            ride_date=
            reservation["ride_date"]
        )
    )


# =========================================================
# 11. 기사 - 노쇼 처리
# =========================================================

@app.route(
    "/driver/reservation/<int:reservation_id>/no-show",
    methods=["POST"]
)
def driver_no_show(
    reservation_id
):

    conn = get_db_connection()


    reservation = conn.execute("""
        SELECT

            r.reservation_id,

            r.student_id,

            r.ride_date,

            r.status,

            s.departure_time

        FROM reservation r

        JOIN shuttle_schedule s
            ON r.schedule_id
            = s.schedule_id

        WHERE
            r.reservation_id = ?
    """, (
        reservation_id,
    )).fetchone()


    if reservation is None:

        conn.close()

        flash(
            "예약 정보를 찾을 수 없습니다."
        )

        return redirect(
            url_for("driver")
        )


    if reservation["status"] != "RESERVED":

        conn.close()

        flash(
            "이미 처리된 예약입니다."
        )

        return redirect(
            url_for(
                "driver",
                ride_date=
                reservation["ride_date"]
            )
        )


    departure_datetime = (
        get_departure_datetime(
            reservation["ride_date"],
            reservation["departure_time"]
        )
    )


    if datetime.now() < departure_datetime:

        conn.close()

        flash(
            "아직 버스 출발 시각이 되지 않았습니다."
        )

        return redirect(
            url_for(
                "driver",
                ride_date=
                reservation["ride_date"]
            )
        )


    conn.execute(
        "BEGIN IMMEDIATE"
    )


    current = conn.execute("""
        SELECT status

        FROM reservation

        WHERE reservation_id = ?
    """, (
        reservation_id,
    )).fetchone()


    if (
        current is None

        or

        current["status"] != "RESERVED"
    ):

        conn.rollback()
        conn.close()

        flash(
            "예약 상태가 이미 변경되었습니다."
        )

        return redirect(
            url_for(
                "driver",
                ride_date=
                reservation["ride_date"]
            )
        )


    conn.execute("""
        UPDATE reservation

        SET status = 'NO_SHOW'

        WHERE reservation_id = ?
    """, (
        reservation_id,
    ))


    no_show_count = get_recent_no_show_count(
        conn,
        reservation["student_id"]
    )


    conn.commit()
    conn.close()


    if no_show_count >= NO_SHOW_LIMIT:

        flash(
            f"노쇼 처리되었습니다. 최근 {NO_SHOW_WINDOW_DAYS}일 "
            f"노쇼 {no_show_count}회로 신규 예약이 제한됩니다."
        )

    else:

        flash(
            f"노쇼 처리되었습니다. 최근 {NO_SHOW_WINDOW_DAYS}일 "
            f"노쇼 {no_show_count}회입니다."
        )


    return redirect(
        url_for(
            "driver",
            ride_date=
            reservation["ride_date"]
        )
    )


# =========================================================
# 로그아웃
# =========================================================

@app.route("/logout")
def logout():

    session.clear()

    return redirect(
        url_for("home")
    )


# =========================================================
# 실행
# =========================================================


# if __name__ == "__main__":  

#     app.run(debug=False)

if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=5000,
        debug=False
    )



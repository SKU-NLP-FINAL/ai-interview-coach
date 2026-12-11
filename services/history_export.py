"""Render an account's finished interview from its stored snapshot."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from html import escape
from io import BytesIO
from pathlib import Path
import subprocess
import wave

import imageio_ffmpeg
import pymupdf


def sections(item):
    questions = {q["question_id"]: q for q in item["questions"]}
    feedback = {f["answer_id"]: f for f in item.get("feedback", [])}
    evidence = {e["evidence_id"]: e for e in item.get("evidence", [])}
    comparisons = {p["current_answer_id"]: p for p in item.get("retry_comparisons", [])}
    grouped = defaultdict(list)
    for answer in item["answers"]:
        grouped[answer["attempt_id"]].append(answer)
    summary = [("완료한 기본 문항", f"{item['completed_questions']} / {item.get('total_questions', 10)}")]
    for phrase in item.get("repeated_phrases", []):
        summary.append(("반복 표현", f"{phrase['phrase']} · {phrase['occurrences']}회"))
    yield "면접 연습 기록", summary, None
    counts = Counter()
    for attempt in item["attempts"]:
        answers = grouped[attempt["attempt_id"]]
        if not answers:
            continue
        base = answers[0]["question_id"]
        counts[base] += 1
        for index, answer in enumerate(answers):
            aid = answer["answer_id"]
            question = questions[answer["question_id"]]
            rows = [("질문", question["text"])]
            for eid in question.get("evidence_ids", []):
                if eid in evidence:
                    src = evidence[eid]
                    rows.append((f"PDF {src['page']}쪽", src["quote"]))
            if answer["input_mode"] == "voice":
                rows.append(("원본 전사", answer["raw_transcript"]))
            rows.append(("확정 답변", answer["confirmed_text"]))
            saved = feedback.get(aid, {})
            for key, label in (("quote","인용"), ("strength","잘한 점"), ("improvement","보완할 점"), ("retry_sentence","재연습 문장")):
                if saved.get(key):
                    rows.append((label, saved[key]))
            pair = comparisons.get(aid, {})
            goal = pair.get("practice_goal") or {}
            evaluation = pair.get("evaluation") or {}
            if goal.get("goal_text"):
                rows.append(("재연습 목표", goal["goal_text"]))
            for key, label in (("change","이전 답변과 비교"), ("next_action","다음 연습"), ("reason","평가 안내")):
                if evaluation.get(key):
                    rows.append((label, evaluation[key]))
            for condition in evaluation.get("conditions", []):
                rows.append(("평가 기준", condition["text"]))
                for key, label in (("previous","이전"), ("current","최근")):
                    verdict = condition[key]
                    rows.append((label, f"{verdict['status']} · {verdict['evidence']}"))
            label = f"꼬리질문 {index}" if index else "기본 질문"
            yield f"{base} · {counts[base]}번째 시도 · {label}", rows, aid if answer["input_mode"] == "voice" else None


@contextmanager
def pages(title, rows):
    markup = "<h1>" + escape(title) + "</h1>" + "".join(
        f"<h3>{escape(label)}</h3><p>{escape(str(value)).replace(chr(10), '<br>')}</p>"
        for label, value in rows
    )
    story = pymupdf.Story(html=f'<html lang="ko"><body>{markup}</body></html>',
                          user_css="body {font-family:sans-serif;color:#172c40} h3 {color:#245d68}")
    buf = BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    rect = pymupdf.paper_rect("a4")
    more = True
    while more:
        device = writer.begin_page(rect)
        more, _ = story.place(rect + (38, 32, -38, -32))
        story.draw(device)
        writer.end_page()
    writer.close()
    with pymupdf.open(stream=buf.getvalue(), filetype="pdf") as doc:
        yield doc


def pdf_report(item):
    with pymupdf.open() as output:
        for title, rows, _ in sections(item):
            with pages(title, rows) as doc:
                output.insert_pdf(doc)
        return output.tobytes(garbage=4, deflate=True)


def encode(folder, args):
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", *args],
                   cwd=folder, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=180)


def mp4_report(item, recordings, folder: Path):
    clips = []
    for i, (title, rows, aid) in enumerate(sections(item)):
        audio = recordings[aid] if aid else None
        with pages(title, rows) as doc:
            duration = 4 * len(doc)
            if audio:
                with wave.open(str(audio), "rb") as wav:
                    duration = max(duration, wav.getnframes() / wav.getframerate())
            names = []
            for j, page in enumerate(doc):
                name = f"page-{i}-{j}.png"
                page.get_pixmap().save(folder / name)
                names.append(name)
            (folder / "slides.txt").write_text("".join(
                f"file '{name}'\nduration {duration / len(doc):.6f}\n" for name in names
            ) + f"file '{names[-1]}'\n", encoding="ascii")
        sound = ["-i", str(audio.resolve())] if audio else ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono"]
        clip = f"part-{i}.mp4"
        encode(folder, ["-f","concat","-safe","1","-i","slides.txt", *sound, "-vf",
                        "pad=ceil(iw/2)*2:ceil(ih/2)*2,fps=5", "-af","apad","-t",str(duration),
                        "-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-ar","44100","-ac","1",clip])
        clips.append(clip)
    (folder / "parts.txt").write_text("".join(f"file '{name}'\n" for name in clips), encoding="ascii")
    encode(folder, ["-f","concat","-safe","1","-i","parts.txt","-c","copy","-movflags","+faststart","review.mp4"])
    return folder / "review.mp4"

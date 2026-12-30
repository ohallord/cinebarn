import os
import shutil
import logging
from guessit import guessit
from media_manager.config import UID, GID, PERMISSIONS
from media_manager.metadata import PROBE_VERSION, get_video_metadata
from media_manager.quality import (
    _SEASON_DIR_RE, _series_key, calculate_quality_score, comparable_path_attrs, tv_series_key, tv_series_name,
)
from media_manager.scanner import guess_int, guess_text, infer_media_type, process_file
from media_manager.database import SyncSessionLocal
from media_manager.models import MediaItem, FileMoveLog

logger = logging.getLogger(__name__)

def _unsafe_source(src_path: str, source_root: str = None) -> bool:
    """A source that is a symlink, or resolves outside the watched folder, would make
    us copy and then truncate a file that was never downloaded."""
    if os.path.islink(src_path):
        return True
    if not source_root:
        return False
    return not os.path.realpath(src_path).startswith(os.path.join(os.path.realpath(source_root), ""))


def _truncate_no_follow(path: str) -> None:
    os.close(os.open(path, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW))


# Audio codecs whose variant (Atmos, DTS-HD, DTS:X) rows probed before
# PROBE_VERSION 2 did not record.
_SUBTYPE_CODECS = ("dts", "truehd", "eac3")


def _compare_scores(new_metadata: dict, src_path: str, existing: MediaItem):
    """(new score, existing score), judged on what is known about both files."""
    new_audio = new_metadata.get("audio_codec") or "unknown"
    existing_score = existing.quality_score or 0

    if (existing.probe_version or 0) < PROBE_VERSION and existing.audio_codec in _SUBTYPE_CODECS:
        probed = get_video_metadata(existing.path) if os.path.isfile(existing.path) else None
        if probed and probed.get("resolution_label") != "Unknown":
            existing_score = calculate_quality_score(
                resolution=probed.get("resolution_label") or "SD",
                height=probed.get("height") or 0,
                audio_codec=probed.get("audio_codec") or "unknown",
                audio_channels=probed.get("audio_channels") or 2,
                bitrate=probed.get("bit_rate") or 0,
                path=existing.path,
                video_codec=probed.get("video_codec"),
                video_bitrate=(probed.get("details") or {}).get("video_bitrate"),
            )
        else:
            # Can't tell which variant the old file has: no credit for the new one's.
            new_audio = new_audio.split()[0].split("-")[0]

    new_score = calculate_quality_score(
        resolution=new_metadata.get("resolution_label") or "SD",
        height=new_metadata.get("height") or 0,
        audio_codec=new_audio,
        audio_channels=new_metadata.get("audio_channels") or 2,
        bitrate=new_metadata.get("bit_rate") or 0,
        video_codec=new_metadata.get("video_codec"),
        video_bitrate=(new_metadata.get("details") or {}).get("video_bitrate"),
        attrs=comparable_path_attrs(src_path, existing.path, existing.hdr_format),
    )
    return new_score, existing_score


def move_if_better(src_path: str, dest_dir: str, media_type: str = None, source_root: str = None):
    """
    Checks if a new file is better than existing versions, copies it, verifies file size,
    records an audit log in PostgreSQL file_move_logs, and truncates the source file.

    Returns the path the file was copied to, or False if nothing was moved.
    """
    session = SyncSessionLocal()
    try:
        if not os.path.exists(src_path):
            logger.error(f"Source file {src_path} does not exist.")
            return False

        if _unsafe_source(src_path, source_root):
            logger.warning(f"[SKIPPED_SYMLINK] {src_path} is a link or resolves outside the watched folder; not touched.")
            return False

        new_metadata = get_video_metadata(src_path)
        if not new_metadata or new_metadata.get("resolution_label") == "Unknown":
            logger.error(f"Could not get valid metadata (ffprobe failed) for {src_path}.")
            return False

        guess = guessit(os.path.basename(src_path))
        title = guess_text(guess, "title", os.path.splitext(os.path.basename(src_path))[0])
        season = guess_int(guess, "season")
        episode = guess_int(guess, "episode")
        
        # The configured type of the watched folder wins; the path only fills a gap.
        m_type = media_type or infer_media_type(src_path, guess.get("type"))

        target_dir = dest_dir
        if m_type == "tv" and season is not None and episode is not None:
            existing, target_dir = _find_tv_existing(session, src_path, title, season, episode, dest_dir)
        else:
            query = session.query(MediaItem).filter(MediaItem.title.ilike(title), MediaItem.media_type == m_type)
            existing = query.all()

        # The new file has to beat every existing copy: keep the closest call.
        if existing:
            compared = [(*_compare_scores(new_metadata, src_path, item), item) for item in existing]
            new_score, existing_score, best_existing = min(compared, key=lambda c: c[0] - c[1])
        else:
            best_existing, existing_score = None, 0
            new_score = calculate_quality_score(
                resolution=new_metadata.get("resolution_label") or "SD",
                height=new_metadata.get("height") or 0,
                audio_codec=new_metadata.get("audio_codec") or "unknown",
                audio_channels=new_metadata.get("audio_channels") or 2,
                bitrate=new_metadata.get("bit_rate") or 0,
                path=src_path,
                video_codec=new_metadata.get("video_codec"),
                video_bitrate=(new_metadata.get("details") or {}).get("video_bitrate"),
            )

        should_move = False

        if not best_existing:
            logger.info(f"[NEW_MEDIA] New media detected: '{title}'. Preparing move to {dest_dir}")
            should_move = True
        elif new_score > existing_score:
            logger.info(f"[HIGHER_QUALITY] Higher quality found for '{title}': {new_score} > {existing_score}. Replacing existing copy.")
            should_move = True
        else:
            logger.info(f"[SKIPPED_QUALITY] Existing version of '{title}' is equal or better ({existing_score} >= {new_score}). Skipping move.")
            audit_entry = FileMoveLog(
                source_path=src_path,
                destination_path=os.path.join(dest_dir, os.path.basename(src_path)),
                media_title=title,
                quality_before=existing_score,
                quality_after=new_score,
                copy_verified=False,
                status="SKIPPED_QUALITY"
            )
            session.add(audit_entry)
            session.commit()
            return False

        if should_move:
            _ensure_dirs(dest_dir, target_dir)

            dest_path = os.path.join(target_dir, os.path.basename(src_path))
            src_size = os.path.getsize(src_path)

            logger.info(f"[COPY_START] Copying {src_path} -> {dest_path}")
            shutil.copy2(src_path, dest_path)

            try:
                os.chown(dest_path, UID, GID)
                os.chmod(dest_path, PERMISSIONS)
            except Exception as e:
                logger.warning(f"Could not update permissions for {dest_path}: {e}")

            # Verify copy exact size match
            if not os.path.exists(dest_path) or os.path.getsize(dest_path) != src_size or src_size == 0:
                logger.error(f"[COPY_FAILED] Copy verification failed for {dest_path}. Source file will NOT be truncated.")
                audit_entry = FileMoveLog(
                    source_path=src_path,
                    destination_path=dest_path,
                    media_title=title,
                    quality_before=existing_score,
                    quality_after=new_score,
                    copy_verified=False,
                    status="FAILED",
                    error_message="Destination size mismatch or missing"
                )
                session.add(audit_entry)
                session.commit()
                return False

            logger.info(f"[COPY_VERIFIED] Verified copy at {dest_path} ({src_size} bytes)")

            # Truncate source file safely
            _truncate_no_follow(src_path)
            logger.info(f"[SOURCE_TRUNCATED] Safely truncated source: {src_path}")

            # Add successful audit log
            audit_entry = FileMoveLog(
                source_path=src_path,
                destination_path=dest_path,
                media_title=title,
                quality_before=existing_score,
                quality_after=new_score,
                copy_verified=True,
                status="SUCCESS"
            )
            session.add(audit_entry)
            session.commit()

            # Index new file in DB
            process_file(dest_path)
            return dest_path

    except Exception as e:
        session.rollback()
        logger.error(f"Error in move_if_better for {src_path}: {e}")
        return False
    finally:
        session.close()


def _set_dir_perms(path: str) -> None:
    try:
        os.chown(path, UID, GID)
        os.chmod(path, 0o775)
    except Exception as e:
        logger.warning(f"Could not update directory permissions for {path}: {e}")


def _ensure_dirs(dest_dir: str, target_dir: str) -> None:
    """Create dest_dir and target_dir (a show/season folder under it, or an
    existing copy's folder) and give the ones we touch 775 + media ownership."""
    to_fix = [dest_dir]
    d = target_dir
    while d and d != dest_dir and not os.path.exists(d):
        to_fix.append(d)
        d = os.path.dirname(d)
    os.makedirs(target_dir, exist_ok=True)
    os.makedirs(dest_dir, exist_ok=True)
    for path in to_fix:
        _set_dir_perms(path)


def _find_show_dir_on_disk(dest_dir: str, key: str):
    try:
        for entry in sorted(os.listdir(dest_dir)):
            full = os.path.join(dest_dir, entry)
            if os.path.isdir(full) and _series_key(entry) == key:
                return full
    except OSError:
        pass
    return None


def _find_tv_existing(session, src_path: str, title: str, season: int, episode: int, dest_dir: str):
    """Match a TV file on series key + season + episode, not MediaItem.title:
    for files in Show/Season N/ the title is the EPISODE title, so a title
    match never found them and every new copy landed loose in the volume root.

    Returns (existing copies, best first; folder the new file should go in).
    """
    series = tv_series_name(src_path, title)
    key = _series_key(series)
    same_season = [
        i for i in session.query(MediaItem).filter(MediaItem.media_type == "tv", MediaItem.season == season)
        if tv_series_key(i.path, i.title) == key
    ]
    same_season.sort(key=lambda i: i.quality_score or 0, reverse=True)
    matches = [i for i in same_season if i.episode == episode]

    def _organized(item):
        return _SEASON_DIR_RE.match(os.path.basename(os.path.dirname(item.path)))

    for item in matches + [i for i in same_season if i.episode != episode]:
        if _organized(item):
            return matches, os.path.dirname(item.path)
    show_dir = _find_show_dir_on_disk(dest_dir, key)
    if not show_dir:
        safe = series.replace(os.sep, " ").strip() or (title or "").replace(os.sep, " ").strip()
        show_dir = os.path.join(dest_dir, safe)
        # "." or ".." from a crafted filename would put the file outside the show folders.
        if safe in ("", ".", ".."):
            raise ValueError(f"Unusable series name {safe!r} in {src_path}")
    return matches, os.path.join(show_dir, f"Season {season}")

"""Parse raw XHS API responses into clean dicts for Apify dataset."""

from __future__ import annotations

import datetime
from typing import Any


def _ts(ms: int | str | None) -> str | None:
    if not ms:
        return None
    try:
        return datetime.datetime.fromtimestamp(int(ms) / 1000).strftime('%Y-%m-%d %H:%M:%S')
    except Exception:
        return None


def parse_user(data: dict) -> dict:
    basic = data.get('basic_info', {})
    interact = data.get('interactions', [])
    stats = {i['type']: i['count'] for i in interact}
    tags = [t.get('name', '') for t in data.get('tags', [])]
    return {
        'type': 'user',
        'user_id': basic.get('userid', ''),
        'nickname': basic.get('nickname', ''),
        'avatar': basic.get('imageb', basic.get('images', '')),
        'red_id': basic.get('red_id', ''),
        'gender': basic.get('gender', 0),
        'ip_location': basic.get('ip_location', ''),
        'desc': basic.get('desc', ''),
        'follows': stats.get('follows', '0'),
        'fans': stats.get('fans', '0'),
        'interaction': stats.get('interaction', '0'),
        'tags': tags,
        'profile_url': f'https://www.xiaohongshu.com/user/profile/{basic.get("userid", "")}',
    }


def parse_note(item: dict) -> dict:
    """Parse a note item from search results, feed, or user_posted API."""
    note_card = item.get('note_card', item)  # search wraps in note_card
    note_id = item.get('id') or note_card.get('note_id', '')

    user = note_card.get('user', {})
    interact = note_card.get('interact_info', {})
    image_list = note_card.get('image_list', [])
    video = note_card.get('video', {})

    # Build image URLs
    images = []
    for img in image_list:
        url = (
            img.get('url_default')
            or img.get('url')
            or (img.get('info_list') or [{}])[0].get('url', '')
        )
        if url:
            images.append(url)

    # Video URL
    video_url = ''
    if video:
        media = video.get('media', {})
        stream = media.get('stream', {})
        for quality in ('h265', 'h264', 'av1'):
            streams = stream.get(quality, [])
            if streams:
                video_url = streams[0].get('master_url', '')
                break

    tags = [t.get('name', '') for t in note_card.get('tag_list', [])]
    note_type = note_card.get('type', 'normal')

    return {
        'type': 'note',
        'note_id': note_id,
        'note_type': note_type,
        'url': f'https://www.xiaohongshu.com/explore/{note_id}',
        'title': note_card.get('title', ''),
        'desc': note_card.get('desc', ''),
        'tags': tags,
        # 'author_id': user.get('user_id', ''),
        # 'author_name': user.get('nickname', ''),
        # 'author_avatar': user.get('avatar', ''),
        # 'likes': interact.get('liked_count', '0'),
        # 'collects': interact.get('collected_count', '0'),
        # 'comments': interact.get('comment_count', '0'),
        # 'shares': interact.get('share_count', '0'),
        'images': images,
        # 'video_url': video_url,
        # 'created_at': _ts(note_card.get('time')),
        # 'ip_location': note_card.get('ip_location', ''),
    }


def parse_comment(comment: dict, note_id: str) -> dict:
    user = comment.get('user_info', {})
    return {
        'type': 'comment',
        'comment_id': comment.get('id', ''),
        'note_id': note_id,
        'content': comment.get('content', ''),
        'user_id': user.get('user_id', ''),
        'nickname': user.get('nickname', ''),
        'avatar': user.get('image', ''),
        'likes': comment.get('like_count', '0'),
        'ip_location': comment.get('ip_location', ''),
        'created_at': _ts(comment.get('create_time')),
        'parent_comment_id': comment.get('target_comment', {}).get('id', ''),
    }


def parse_search_notes(data: dict) -> tuple[list[dict], bool]:
    """Return (notes, has_more) from search API response."""
    items = data.get('items', [])
    notes = [parse_note(item) for item in items if item.get('model_type') == 'note']
    has_more = data.get('has_more', False)
    return notes, has_more


def parse_user_notes(data: dict) -> tuple[list[dict], bool, str]:
    """Return (notes, has_more, cursor) from user_posted API response."""
    items = data.get('notes', [])
    notes = [parse_note(item) for item in items]
    has_more = data.get('has_more', False)
    cursor = data.get('cursor', '')
    return notes, has_more, cursor


def parse_note_detail(data: dict) -> dict | None:
    items = data.get('items', [])
    if not items:
        return None
    return parse_note(items[0])


def parse_comments(data: dict, note_id: str) -> tuple[list[dict], bool, str]:
    """Return (comments, has_more, cursor) from comment API response."""
    raw = data.get('comments', [])
    comments = [parse_comment(c, note_id) for c in raw]
    has_more = data.get('has_more', False)
    cursor = data.get('cursor', '')
    return comments, has_more, cursor

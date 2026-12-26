from datetime import datetime
from urllib.parse import urlencode

from pattic.choices import Kind

from .base import ApiAdapter, Item

UPDATES_TAG = 'updates'
REGULAR_POST = 1  # Others are moderator actions, small actions and staff-only whispers.
CHUNK = 20


class Discourse(ApiAdapter):
    """Topics in public categories. The API key belongs to an administrator, so it also returns private content."""
    source = 'forum'
    site_setting = 'DISCOURSE_SITE'

    def credentials(self):
        return {'Api-Key': self.secret('DISCOURSE_API_KEY'), 'Api-Username': 'system'}

    def topics(self):
        """The whole list, oldest first: new activity cannot move a topic between pages, and new topics come last."""
        topics, page = {}, 0
        while True:
            listing = self.get(f'/latest.json?order=created&ascending=true&page={page}&per_page=100')['topic_list']
            topics.update((topic['id'], topic) for topic in listing['topics'])
            if not listing['topics'] or not listing.get('more_topics_url'):
                return list(topics.values())
            page += 1

    def posts(self, topic):
        """Public posts in order; the topic response holds only the first 20."""
        stream = topic['post_stream']
        posts = {post['id']: post for post in stream['posts']}
        missing = [pk for pk in stream['stream'] if pk not in posts]
        for start in range(0, len(missing), CHUNK):
            query = urlencode([('post_ids[]', pk) for pk in missing[start:start + CHUNK]])
            more = self.get(f'/t/{topic["id"]}/posts.json?{query}')
            posts.update((post['id'], post) for post in more['post_stream']['posts'])
        return [post for post in sorted(posts.values(), key=lambda post: post['post_number'])
                if post['post_type'] == REGULAR_POST and not post.get('hidden')
                and not post.get('deleted_at') and not post.get('user_deleted')]

    def calls(self):
        self.require_public('/site.json')
        categories = {category['id']: category['name'] for category in self.get('/site.json')['categories']
                      if category.get('read_restricted') is False}
        for listed in self.topics():
            if listed['category_id'] not in categories:
                self.left_out['in a restricted category'] += 1
                continue
            if not listed['visible']:
                self.left_out['unlisted'] += 1
                continue
            item = None
            with self.skip_deleted():
                item = self.item(listed['id'], categories)
            if item:
                yield item

    def item(self, pk, categories):
        topic = self.get(f'/t/{pk}.json')
        posts = self.posts(topic)
        if topic['category_id'] not in categories or topic.get('deleted_at') or not posts:
            self.left_out['no longer public'] += 1
            return None
        tags = [tag['slug'] if isinstance(tag, dict) else tag for tag in topic['tags']]
        url = f'{self.base_url}/t/{topic["slug"]}/{topic["id"]}'
        kind = Kind.ANNOUNCEMENT if UPDATES_TAG in tags else Kind.QA
        created = datetime.fromisoformat(topic['created_at'])
        answer = next((post for post in posts if post.get('accepted_answer')), None)
        return Item(
            source=self.source, source_id=str(topic['id']), kind=kind, title=topic['title'], source_url=url,
            updated_at=max(datetime.fromisoformat(post['updated_at']) for post in posts), published_at=created,
            asked_at=created if kind == Kind.QA else None,
            answered_at=datetime.fromisoformat(answer['created_at']) if answer else None,
            answered_by=self.author(answer) if answer else '',
            category=categories[topic['category_id']], tags=tags,
            text='\n\n'.join(
                f'--- Post {post["post_number"]} by {self.author(post)}, {post["created_at"][:10]}'
                f'{", accepted answer" if post is answer else ""} ---\n{self.markdown(post["cooked"], url)}'
                for post in posts))

    @staticmethod
    def author(post):
        return post.get('name') or post['username']

from datetime import datetime

from .base import ApiAdapter, Item

JOB = 'job'  # Not a pattic.choices.Kind: a job is a pattic.models.JobListing.
PAGE_SIZE = 100


def when(value):
    return datetime.fromisoformat(value) if value else None


class AikyamJobs(ApiAdapter):
    """Every job in the public feed. It has no field for the line of work, so the LLM step picks the finance jobs."""
    source = 'jobs'
    site_setting = 'JOBS_URL'

    def credentials(self):
        return {}

    def listing(self):
        """The whole feed or an error: a job missing from it is treated as withdrawn."""
        jobs, page = {}, 1
        while True:
            data = self.get(f'/api/jobs?pagination%5Bpage%5D={page}&pagination%5BpageSize%5D={PAGE_SIZE}')
            jobs.update((str(job['id']), job) for job in data['data'])
            pagination = data['meta']['pagination']
            if page >= pagination['pageCount']:
                if not jobs or len(jobs) != pagination['total']:
                    raise ValueError(f'The jobs feed gave {len(jobs)} of {pagination["total"]} jobs.')
                return jobs
            page += 1

    def calls(self):
        jobs = self.listing()
        self.listed = set(jobs)
        for pk, job in jobs.items():
            if not self.wanted(pk):
                continue
            skills = [str(skill) for skill in job.get('skills') or []]
            yield Item(
                source=self.source, source_id=pk, kind=JOB, title=job['title'], source_url=f'{self.base_url}/jobs/{job["slug"]}',
                updated_at=when(job['updatedAt']), published_at=when(job.get('publishedAt')),
                data={'excerpt': job.get('excerpt') or '', 'location': job.get('location') or '',
                      'job_type': job.get('jobType') or '', 'salary': job.get('salary') or '', 'skills': skills,
                      'closes_at': when(job.get('closingDate'))},
                text='\n\n'.join(filter(None, [job.get('excerpt'), 'Skills: ' + '; '.join(skills) if skills else '',
                                               job.get('description')])))

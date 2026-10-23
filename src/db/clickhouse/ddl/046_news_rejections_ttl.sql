-- news_rejections (045) keeps refused model output for review; 90 days is
-- enough to review it and to back the GDELT job's recent-rejection skip.
ALTER TABLE news_rejections MODIFY TTL at + INTERVAL 90 DAY;

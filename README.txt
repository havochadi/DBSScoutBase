INF2003 Database Systems - Group 54 - Scoutbase: recruitment intelligence for football managers
================================================

FIRST: make the source-code zip
    Group54_Source_Code.zip (about 172 MB) is over GitHub's 100 MB file limit, so the
    repository keeps the same files unzipped in 1_Final_submission_29_Nov/Group54_Source_Code.
    From the repository folder, after committing any changes, run:
        git -c core.autocrlf=false archive --format=zip -o 1_Final_submission_29_Nov/Group54_Source_Code.zip HEAD:1_Final_submission_29_Nov/Group54_Source_Code
    It contains only committed files (never .env, .venv or caches), with one top-level
    folder, scoutbase.

1_Final_submission_29_Nov    XSite group dropbox, 29 Nov, 11:30 pm
    The brief asks for ONE .zip containing the final report (PDF), the slides (PPTX),
    the video (MP4) and the source code (zip). This folder has three of the four:
        Group54_Final_Report.pdf
        Group54_Slides.pptx
        Group54_Source_Code.zip     source code, data and user manual (made as above)
    Record the video with the script in 3_Working_files, save it in this folder as
    Group54_Video.mp4, then zip the four files and submit that zip. (The unzipped
    Group54_Source_Code folder is for the repository only; do not submit it separately.)

2_Progress_report_4_Oct      XSite group dropbox, 4 Oct, 11:30 pm
        Group54_Progress_Report.pdf  single file, 2 pages

3_Working_files              not for submission
        Group54_Final_Report.docx, Group54_Progress_Report.docx   editable versions
        Group54_Video_Script.pdf / .docx    recording plan, run sheet and script
        demo_clips/                         the four demo clips embedded in the slides, as MP4s
        Group54_User_Manual.pdf             the manual inside the source-code zip
        report_sources.zip                  rebuilds the reports, slides and video
                                            script from the benchmark results

Before submitting
    - Confirm the player-link review. The 65 verdicts in
      Group54_Source_Code/scoutbase/data/quality/link_review_verdicts.csv are marked
      "AI-assisted (to confirm)": check each one against Transfermarkt and StatsBomb, fix
      any verdict you disagree with and put your name in reviewed_by. Then run
      python -m etl.data_quality and rebuild the documents: Appendix E of the final
      report quotes these figures.
    - Record the video. The script (3_Working_files/Group54_Video_Script.pdf) runs about
      9 min including the 30 s skit; the demos are pre-recorded clips that play inside slides
      8, 9, 10 and 13 (narrate over them). The app was restructured around a football manager's recruitment workflow
      (squad audit, target finder, AI fair value, shortlist pipeline, transfer plans): slides
      1, 2, 4-10, 13, 14 and 18 and their speaker notes changed. Before each take run
      python -m etl.seed_demo --reset so the demo starts from the same state.
    - The setup now also installs scikit-learn (requirements.txt) and trains the AI model
      (about 1 minute); python -m etl.setup_all does both.
    - Confirm Appendix C (team contributions) and Appendix D (use of generative AI)
      in the final report.
    - Add student IDs to the covers if the module requires them.
    - The benchmark was re-run on PostgreSQL 17 and MongoDB 8.0 on 23 Sep and the
      documents were rebuilt from it. If you run it again (user manual, section 9),
      rebuild them with report_sources.zip (see its README.txt).
    - The PDFs were exported from Word; the final report's body ends on page 10.

-- =============================================================================
-- Scoutbase | 07 - application reference data (formations, roles, position fit)
-- Pitch coordinates: x 0 (left touchline) -> 100 (right), y 0 (own goal) -> 100
-- =============================================================================

INSERT INTO slot_roles (role_code, label, position_group) VALUES
    ('GK',  'Goalkeeper',             'Goalkeeper'),
    ('CB',  'Centre-back',            'Defender'),
    ('LB',  'Left-back',              'Defender'),
    ('RB',  'Right-back',             'Defender'),
    ('LWB', 'Left wing-back',         'Defender'),
    ('RWB', 'Right wing-back',        'Defender'),
    ('DM',  'Defensive midfielder',   'Midfield'),
    ('CM',  'Central midfielder',     'Midfield'),
    ('AM',  'Attacking midfielder',   'Midfield'),
    ('LM',  'Left midfielder',        'Midfield'),
    ('RM',  'Right midfielder',       'Midfield'),
    ('LW',  'Left winger',            'Attack'),
    ('RW',  'Right winger',           'Attack'),
    ('ST',  'Striker',                'Attack'),
    ('SUB', 'Substitute',             NULL)
ON CONFLICT (role_code) DO NOTHING;

INSERT INTO position_fit (role_code, position, fit) VALUES
    ('GK','Goalkeeper',100),
    ('CB','Centre-Back',100), ('CB','Sweeper',95), ('CB','Defender',80), ('CB','Defensive Midfield',60),
    ('CB','Left-Back',55), ('CB','Right-Back',55),
    ('LB','Left-Back',100), ('LB','Defender',70), ('LB','Left Midfield',60), ('LB','Right-Back',55),
    ('LB','Centre-Back',50), ('LB','Left Winger',40),
    ('RB','Right-Back',100), ('RB','Defender',70), ('RB','Right Midfield',60), ('RB','Left-Back',55),
    ('RB','Centre-Back',50), ('RB','Right Winger',40),
    ('LWB','Left-Back',90), ('LWB','Left Midfield',85), ('LWB','Left Winger',65), ('LWB','Defender',60), ('LWB','Right-Back',50),
    ('RWB','Right-Back',90), ('RWB','Right Midfield',85), ('RWB','Right Winger',65), ('RWB','Defender',60), ('RWB','Left-Back',50),
    ('DM','Defensive Midfield',100), ('DM','Central Midfield',85), ('DM','Midfield',75), ('DM','Centre-Back',60),
    ('DM','Attacking Midfield',50),
    ('CM','Central Midfield',100), ('CM','Defensive Midfield',85), ('CM','Attacking Midfield',85), ('CM','Midfield',80),
    ('CM','Left Midfield',60), ('CM','Right Midfield',60),
    ('AM','Attacking Midfield',100), ('AM','Second Striker',85), ('AM','Central Midfield',80), ('AM','Midfield',70),
    ('AM','Left Winger',65), ('AM','Right Winger',65), ('AM','Centre-Forward',50),
    ('LM','Left Midfield',100), ('LM','Left Winger',85), ('LM','Midfield',70), ('LM','Central Midfield',60),
    ('LM','Right Midfield',60), ('LM','Left-Back',55),
    ('RM','Right Midfield',100), ('RM','Right Winger',85), ('RM','Midfield',70), ('RM','Central Midfield',60),
    ('RM','Left Midfield',60), ('RM','Right-Back',55),
    ('LW','Left Winger',100), ('LW','Left Midfield',85), ('LW','Right Winger',75), ('LW','Attack',75),
    ('LW','Second Striker',60), ('LW','Attacking Midfield',60), ('LW','Centre-Forward',50),
    ('RW','Right Winger',100), ('RW','Right Midfield',85), ('RW','Left Winger',75), ('RW','Attack',75),
    ('RW','Second Striker',60), ('RW','Attacking Midfield',60), ('RW','Centre-Forward',50),
    ('ST','Centre-Forward',100), ('ST','Second Striker',90), ('ST','Attack',80), ('ST','Left Winger',55),
    ('ST','Right Winger',55), ('ST','Attacking Midfield',50)
ON CONFLICT DO NOTHING;

-- the bench accepts every position
INSERT INTO position_fit (role_code, position, fit)
SELECT 'SUB', pos, 100 FROM unnest(ARRAY['Goalkeeper','Centre-Back','Sweeper','Left-Back','Right-Back',
    'Defensive Midfield','Central Midfield','Attacking Midfield','Left Midfield','Right Midfield',
    'Left Winger','Right Winger','Second Striker','Centre-Forward','Defender','Midfield','Attack']) AS pos
ON CONFLICT DO NOTHING;

INSERT INTO formations (formation_id, code, name, description) VALUES
    (1, '4-3-3',   'Four-three-three', 'Holding midfielder behind two eights; wingers stretch the pitch.'),
    (2, '4-2-3-1', 'Double pivot',     'Two screening midfielders, a No.10 and inverted wide forwards.'),
    (3, '4-4-2',   'Classic flat four','Two banks of four with a front two.'),
    (4, '3-5-2',   'Wing-back system', 'Back three, wing-backs provide width, two strikers.'),
    (5, '3-4-3',   'Attacking back three','Back three with a front three and wide midfielders.'),
    (6, '5-3-2',   'Low block',        'Five at the back, compact midfield three, counter-attacking pair.')
ON CONFLICT (formation_id) DO NOTHING;

INSERT INTO formation_slots (formation_id, slot_code, role_code, x, y, sort_order) VALUES
    -- 4-3-3
    (1,'GK','GK',50,6,1), (1,'LB','LB',12,27,2), (1,'LCB','CB',37,22,3), (1,'RCB','CB',63,22,4), (1,'RB','RB',88,27,5),
    (1,'DM','DM',50,40,6), (1,'LCM','CM',29,53,7), (1,'RCM','CM',71,53,8),
    (1,'LW','LW',15,76,9), (1,'ST','ST',50,85,10), (1,'RW','RW',85,76,11),
    -- 4-2-3-1
    (2,'GK','GK',50,6,1), (2,'LB','LB',12,27,2), (2,'LCB','CB',37,22,3), (2,'RCB','CB',63,22,4), (2,'RB','RB',88,27,5),
    (2,'LDM','DM',37,42,6), (2,'RDM','DM',63,42,7),
    (2,'LW','LW',15,66,8), (2,'CAM','AM',50,63,9), (2,'RW','RW',85,66,10), (2,'ST','ST',50,86,11),
    -- 4-4-2
    (3,'GK','GK',50,6,1), (3,'LB','LB',12,27,2), (3,'LCB','CB',37,22,3), (3,'RCB','CB',63,22,4), (3,'RB','RB',88,27,5),
    (3,'LM','LM',12,55,6), (3,'LCM','CM',38,49,7), (3,'RCM','CM',62,49,8), (3,'RM','RM',88,55,9),
    (3,'LST','ST',38,84,10), (3,'RST','ST',62,84,11),
    -- 3-5-2
    (4,'GK','GK',50,6,1), (4,'LCB','CB',27,23,2), (4,'CB','CB',50,20,3), (4,'RCB','CB',73,23,4),
    (4,'LWB','LWB',9,50,5), (4,'LCM','CM',32,54,6), (4,'DM','DM',50,42,7), (4,'RCM','CM',68,54,8), (4,'RWB','RWB',91,50,9),
    (4,'LST','ST',38,84,10), (4,'RST','ST',62,84,11),
    -- 3-4-3
    (5,'GK','GK',50,6,1), (5,'LCB','CB',27,23,2), (5,'CB','CB',50,20,3), (5,'RCB','CB',73,23,4),
    (5,'LM','LM',11,52,5), (5,'LCM','CM',38,48,6), (5,'RCM','CM',62,48,7), (5,'RM','RM',89,52,8),
    (5,'LW','LW',18,78,9), (5,'ST','ST',50,86,10), (5,'RW','RW',82,78,11),
    -- 5-3-2
    (6,'GK','GK',50,6,1), (6,'LWB','LWB',9,34,2), (6,'LCB','CB',30,22,3), (6,'CB','CB',50,19,4), (6,'RCB','CB',70,22,5),
    (6,'RWB','RWB',91,34,6), (6,'LCM','CM',30,54,7), (6,'CM','CM',50,48,8), (6,'RCM','CM',70,54,9),
    (6,'LST','ST',38,84,10), (6,'RST','ST',62,84,11)
ON CONFLICT DO NOTHING;

-- seven bench slots per formation
INSERT INTO formation_slots (formation_id, slot_code, role_code, x, y, sort_order, is_starter)
SELECT f.formation_id, 'SUB' || i, 'SUB', 8 + (i - 1) * 14, 0, 11 + i, FALSE
FROM formations f CROSS JOIN generate_series(1, 7) AS i
ON CONFLICT DO NOTHING;

-- adjacency (chemistry links); least()/greatest() store each edge once (slot_a < slot_b)
INSERT INTO formation_links (formation_id, slot_a, slot_b)
SELECT fid, least(a, b), greatest(a, b) FROM (VALUES
    (1,'GK','LCB'),(1,'GK','RCB'),(1,'LCB','RCB'),(1,'LB','LCB'),(1,'RB','RCB'),(1,'LB','LCM'),(1,'RB','RCM'),
    (1,'DM','LCB'),(1,'DM','RCB'),(1,'DM','LCM'),(1,'DM','RCM'),(1,'LCM','LW'),(1,'RCM','RW'),(1,'DM','ST'),
    (1,'LW','ST'),(1,'RW','ST'),
    (2,'GK','LCB'),(2,'GK','RCB'),(2,'LCB','RCB'),(2,'LB','LCB'),(2,'RB','RCB'),(2,'LB','LDM'),(2,'RB','RDM'),
    (2,'LCB','LDM'),(2,'RCB','RDM'),(2,'LDM','RDM'),(2,'CAM','LDM'),(2,'CAM','RDM'),(2,'LB','LW'),(2,'RB','RW'),
    (2,'CAM','LW'),(2,'CAM','RW'),(2,'CAM','ST'),(2,'LW','ST'),(2,'RW','ST'),
    (3,'GK','LCB'),(3,'GK','RCB'),(3,'LCB','RCB'),(3,'LB','LCB'),(3,'RB','RCB'),(3,'LB','LM'),(3,'RB','RM'),
    (3,'LCB','LCM'),(3,'RCB','RCM'),(3,'LCM','LM'),(3,'LCM','RCM'),(3,'RCM','RM'),(3,'LM','LST'),(3,'RM','RST'),
    (3,'LCM','LST'),(3,'RCM','RST'),(3,'LST','RST'),
    (4,'CB','GK'),(4,'GK','LCB'),(4,'GK','RCB'),(4,'CB','LCB'),(4,'CB','RCB'),(4,'LCB','LWB'),(4,'RCB','RWB'),
    (4,'CB','DM'),(4,'LCM','LWB'),(4,'RCM','RWB'),(4,'DM','LCM'),(4,'DM','RCM'),(4,'LCM','LST'),(4,'RCM','RST'),
    (4,'LST','RST'),
    (5,'CB','GK'),(5,'GK','LCB'),(5,'GK','RCB'),(5,'CB','LCB'),(5,'CB','RCB'),(5,'LCB','LM'),(5,'RCB','RM'),
    (5,'CB','LCM'),(5,'CB','RCM'),(5,'LCM','LM'),(5,'LCM','RCM'),(5,'RCM','RM'),(5,'LM','LW'),(5,'RM','RW'),
    (5,'LCM','ST'),(5,'RCM','ST'),(5,'LW','ST'),(5,'RW','ST'),
    (6,'GK','LCB'),(6,'CB','GK'),(6,'GK','RCB'),(6,'LCB','LWB'),(6,'CB','LCB'),(6,'CB','RCB'),(6,'RCB','RWB'),
    (6,'LCM','LWB'),(6,'RCM','RWB'),(6,'CB','CM'),(6,'CM','LCM'),(6,'CM','RCM'),(6,'LCM','LST'),(6,'RCM','RST'),
    (6,'CM','LST'),(6,'CM','RST'),(6,'LST','RST')
) AS v(fid, a, b)
ON CONFLICT DO NOTHING;
